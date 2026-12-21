"""Копирование баг-репорта со скриншотами в системный буфер обмена."""

from __future__ import annotations

import os
import time

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_CF_HTML_HEADER = (
    "Version:0.9\r\n"
    "StartHTML:{start_html:010d}\r\n"
    "EndHTML:{end_html:010d}\r\n"
    "StartFragment:{start_fragment:010d}\r\n"
    "EndFragment:{end_fragment:010d}\r\n"
)


def build_cf_html(html_document: str) -> bytes:
    """Обернуть HTML в формат Windows Clipboard HTML Format с корректными смещениями.

    Смещения считаются в байтах UTF-8. Фрагментом считается содержимое ``<body>``,
    чтобы Word и другие приложения вставляли именно отчёт, а не обёртку документа.
    """
    document = html_document.encode("utf-8")
    header_bytes = _CF_HTML_HEADER.format(
        start_html=0, end_html=0, start_fragment=0, end_fragment=0
    ).encode("ascii")
    start_html = len(header_bytes)
    end_html = start_html + len(document)

    fragment_start = 0
    fragment_end = len(document)
    body_open = document.find(b"<body")
    body_close = document.rfind(b"</body>")
    if body_open >= 0 and body_close > body_open:
        body_tag_end = document.find(b">", body_open)
        if 0 <= body_tag_end < body_close:
            fragment_start = body_tag_end + 1
            fragment_end = body_close

    start_fragment = start_html + fragment_start
    end_fragment = start_html + fragment_end
    header = _CF_HTML_HEADER.format(
        start_html=start_html,
        end_html=end_html,
        start_fragment=start_fragment,
        end_fragment=end_fragment,
    ).encode("ascii")
    return header + document


def _set_clipboard_bytes(user32, kernel32, format_id, data: bytes) -> bool:
    import ctypes

    handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not handle:
        return False
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        return False
    try:
        ctypes.memmove(pointer, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    if not user32.SetClipboardData(format_id, handle):
        kernel32.GlobalFree(handle)
        return False
    return True


def _copy_windows(html: str, rtf: str, text: str) -> bool:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    html_format = user32.RegisterClipboardFormatW("HTML Format")
    rtf_format = user32.RegisterClipboardFormatW("Rich Text Format")
    if not html_format or not rtf_format:
        return False

    attempts = 10
    for attempt in range(attempts):
        if user32.OpenClipboard(None):
            break
        if attempt + 1 < attempts:
            time.sleep(0.02)
    else:
        return False

    rich_written = False
    try:
        if not user32.EmptyClipboard():
            return False
        formats = (
            # RTF ставим первым: Office выбирает его и получает встроенные картинки.
            (rtf_format, rtf.encode("ascii") + b"\x00"),
            (html_format, build_cf_html(html) + b"\x00"),
            (_CF_UNICODETEXT, (text + "\x00").encode("utf-16-le")),
        )
        for format_id, data in formats:
            if _set_clipboard_bytes(user32, kernel32, format_id, data):
                if format_id in (rtf_format, html_format):
                    rich_written = True
        return rich_written
    finally:
        user32.CloseClipboard()


def copy_rich_clipboard(html: str, rtf: str, text: str) -> bool:
    """Положить отчёт в буфер как RTF, HTML и обычный Unicode-текст.

    Возвращает ``True``, если хотя бы один формат с картинками записан. На
    не-Windows системах возвращает ``False`` — вызывающая сторона сама копирует
    текст доступным ей способом.
    """
    if os.name != "nt":
        return False
    try:
        return _copy_windows(html, rtf, text)
    except (OSError, ValueError):
        return False
