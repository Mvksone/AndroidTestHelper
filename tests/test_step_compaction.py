"""Тесты свёртки сценария сканирования штрихкода."""

from __future__ import annotations

import unittest

from android_test_helper.models import Step, UiElement
from android_test_helper.report import humanize_step, user_step_items
from android_test_helper.step_compaction import compact_scan_chain


SHADE = (
    "Панель уведомлений Интернет AndroidWifi Bluetooth Вкл. "
    "Axelot Barcode Emulator Введите ШК Введите ШК"
)


def scan_steps() -> list[Step]:
    return [
        Step(
            "tap",
            "Тап: кнопка «9 Приемка»",
            screen_title="Привет, Кузин Константин!",
            fragment="SelectTaskQueueFragment",
        ),
        Step(
            "swipe",
            "Свайп: элемент «Status Bar Background»",
            result=f"открылся экран «{SHADE}»",
            screen_title="0 /",
            fragment="StepSkuFragment",
        ),
        Step(
            "tap",
            "Тап: кнопка «Введите ШК»",
            element=UiElement(text="Введите ШК", class_name="android.widget.Button"),
            screen_title=SHADE,
        ),
        Step(
            "long_press",
            "Долгое нажатие: поле ввода «Введите ШК»",
            element=UiElement(text="Введите ШК", class_name="android.widget.EditText"),
            screen_title=SHADE,
        ),
        Step(
            "tap",
            "Тап: кнопка «Вставить»",
            element=UiElement(text="Вставить", class_name="android.widget.Button"),
            screen_title=SHADE,
        ),
        Step(
            "input",
            "Ввод текста в поле «Введите ШК»",
            element=UiElement(
                hint="Введите ШК",
                class_name="android.widget.EditText",
                editable=True,
            ),
            input_text="0155522288855500217300019935001",
            screen_title=SHADE,
        ),
        Step(
            "tap",
            "Тап: кнопка «Отправить»",
            element=UiElement(text="Отправить", class_name="android.widget.Button"),
            screen_title=SHADE,
        ),
    ]


class ScanCompactionTests(unittest.TestCase):
    def test_scan_chain_is_replaced_with_one_user_step(self) -> None:
        steps = scan_steps()
        compacted = compact_scan_chain(steps)
        self.assertIsNotNone(compacted)
        assert compacted is not None
        synthetic, _, chain_steps = compacted
        self.assertEqual(synthetic.action, "scan")
        self.assertEqual(
            humanize_step(synthetic),
            "Отсканировать «0155522288855500217300019935001»",
        )
        self.assertEqual(len(chain_steps), 6)
        self.assertTrue(all(step.raw_only for step in chain_steps))
        self.assertFalse(steps[0].raw_only)
        self.assertEqual(steps[-1], synthetic)
        self.assertEqual(
            [step for _, step in user_step_items(steps)],
            [steps[0], synthetic],
        )
        self.assertIsNone(compact_scan_chain(steps))

    def test_chain_without_send_button_is_not_compacted(self) -> None:
        steps = scan_steps()[:-1]
        self.assertIsNone(compact_scan_chain(steps))
        self.assertFalse(any(step.raw_only for step in steps))

    def test_notification_shade_without_brand_is_supported(self) -> None:
        steps = scan_steps()
        for step in steps:
            step.result = step.result.replace("Axelot Barcode Emulator ", "")
            step.screen_title = step.screen_title.replace(
                "Axelot Barcode Emulator ", ""
            )
        compacted = compact_scan_chain(steps)
        self.assertIsNotNone(compacted)


if __name__ == "__main__":
    unittest.main()
