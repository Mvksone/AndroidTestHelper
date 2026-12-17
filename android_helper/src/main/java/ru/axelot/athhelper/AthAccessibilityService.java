package ru.axelot.athhelper;

import android.accessibilityservice.AccessibilityService;
import android.graphics.Rect;
import android.os.Build;
import android.util.Log;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

/**
 * Отдельный APK-помощник: слушает AccessibilityService и отправляет события
 * на настольный компьютер по TCP (после adb forward).
 */
public class AthAccessibilityService extends AccessibilityService {
    private static final String TAG = "ATHHelper";
    public static final int PORT = 47654;
    private static final int PROTOCOL = 1;

    private volatile boolean serverRunning;
    private volatile boolean writerRunning;
    private ServerSocket serverSocket;
    private Thread serverThread;
    private Thread writerThread;
    private final LinkedBlockingQueue<String> outbox = new LinkedBlockingQueue<>(1024);
    private final CopyOnWriteArrayList<Client> clients = new CopyOnWriteArrayList<>();

    private static final class Client {
        final Socket socket;
        final BufferedWriter writer;

        Client(Socket socket) throws IOException {
            this.socket = socket;
            this.writer = new BufferedWriter(
                    new OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8)
            );
        }

        void send(String line) throws IOException {
            synchronized (this) {
                writer.write(line);
                writer.write('\n');
                writer.flush();
            }
        }

        void close() {
            try {
                socket.close();
            } catch (IOException ignored) {
            }
        }
    }

    @Override
    public void onServiceConnected() {
        super.onServiceConnected();
        Log.i(TAG, "Accessibility service connected");
        startServer();
    }

    private synchronized void startServer() {
        if (serverRunning) {
            return;
        }
        serverRunning = true;
        writerRunning = true;
        writerThread = new Thread(() -> {
            while (writerRunning || !outbox.isEmpty()) {
                String line;
                try {
                    line = outbox.poll(250, TimeUnit.MILLISECONDS);
                } catch (InterruptedException exc) {
                    break;
                }
                if (line != null) {
                    broadcast(line);
                }
            }
        }, "ath-helper-writer");
        writerThread.setDaemon(true);
        writerThread.start();
        serverThread = new Thread(() -> {
            try {
                ServerSocket socket = new ServerSocket(
                        PORT,
                        8,
                        InetAddress.getByName("127.0.0.1")
                );
                serverSocket = socket;
                while (serverRunning) {
                    Socket accepted = socket.accept();
                    accepted.setTcpNoDelay(true);
                    Client client = new Client(accepted);
                    clients.add(client);
                    Log.i(TAG, "Client connected");
                    sendHello(client);
                    startClientReader(client);
                }
            } catch (IOException exc) {
                if (serverRunning) {
                    Log.w(TAG, "Helper server stopped", exc);
                }
            } finally {
                serverRunning = false;
                closeClients();
            }
        }, "ath-helper-server");
        serverThread.setDaemon(true);
        serverThread.start();
    }

    private void sendHello(Client client) {
        try {
            JSONObject hello = new JSONObject();
            hello.put("type", "hello");
            hello.put("protocol", PROTOCOL);
            hello.put("service", "AthAccessibilityService");
            client.send(hello.toString());
        } catch (Exception exc) {
            Log.w(TAG, "Hello send failed", exc);
            clients.remove(client);
            client.close();
        }
    }

    private void startClientReader(Client client) {
        Thread readerThread = new Thread(() -> {
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(client.socket.getInputStream(), StandardCharsets.UTF_8)
            )) {
                String line;
                while (serverRunning && (line = reader.readLine()) != null) {
                    handleCommand(client, line);
                }
            } catch (IOException ignored) {
            } finally {
                clients.remove(client);
                client.close();
            }
        }, "ath-helper-client-reader");
        readerThread.setDaemon(true);
        readerThread.start();
    }

    private void handleCommand(Client client, String line) {
        try {
            JSONObject command = new JSONObject(line);
            if (!"dump".equals(command.optString("type"))) {
                return;
            }
            JSONObject response = new JSONObject();
            response.put("type", "snapshot");
            response.put("id", command.optInt("id", 0));
            response.put("xml", dumpHierarchy());
            client.send(response.toString());
        } catch (Exception exc) {
            Log.w(TAG, "Command failed", exc);
        }
    }

    private String dumpHierarchy() {
        StringBuilder xml = new StringBuilder(8192);
        xml.append("<hierarchy rotation=\"0\">");
        int[] count = {0};
        AccessibilityNodeInfo root = null;
        try {
            root = getRootInActiveWindow();
            if (root != null) {
                appendNodeXml(root, xml, 0, count);
            } else {
                List<AccessibilityWindowInfo> windows = getWindows();
                if (windows != null) {
                    for (AccessibilityWindowInfo window : windows) {
                        AccessibilityNodeInfo windowRoot = window.getRoot();
                        if (windowRoot == null) {
                            continue;
                        }
                        try {
                            appendNodeXml(windowRoot, xml, 0, count);
                        } finally {
                            if (Build.VERSION.SDK_INT < 33) {
                                windowRoot.recycle();
                            }
                        }
                    }
                }
            }
        } catch (Exception exc) {
            Log.w(TAG, "Hierarchy dump failed", exc);
        } finally {
            if (root != null && Build.VERSION.SDK_INT < 33) {
                root.recycle();
            }
        }
        xml.append("</hierarchy>");
        return xml.toString();
    }

    private void appendNodeXml(
            AccessibilityNodeInfo node,
            StringBuilder xml,
            int depth,
            int[] count
    ) {
        if (node == null || depth > 60 || count[0] >= 3000) {
            return;
        }
        Rect rect = new Rect();
        node.getBoundsInScreen(rect);
        if (rect.width() <= 0 || rect.height() <= 0) {
            return;
        }
        count[0]++;
        String className = textOf(node.getClassName());
        xml.append("<node");
        xml.append(" index=\"").append(count[0]).append('"');
        appendAttribute(xml, "text", textOf(node.getText()));
        appendAttribute(xml, "resource-id", textOf(node.getViewIdResourceName()));
        appendAttribute(xml, "class", className);
        appendAttribute(xml, "package", textOf(node.getPackageName()));
        appendAttribute(xml, "content-desc", textOf(node.getContentDescription()));
        appendAttribute(xml, "checkable", String.valueOf(node.isCheckable()));
        appendAttribute(xml, "checked", String.valueOf(node.isChecked()));
        appendAttribute(xml, "clickable", String.valueOf(node.isClickable()));
        appendAttribute(xml, "enabled", String.valueOf(node.isEnabled()));
        appendAttribute(xml, "focusable", String.valueOf(node.isFocusable()));
        appendAttribute(xml, "focused", String.valueOf(node.isFocused()));
        appendAttribute(xml, "scrollable", String.valueOf(node.isScrollable()));
        appendAttribute(xml, "long-clickable", String.valueOf(node.isLongClickable()));
        appendAttribute(xml, "password", String.valueOf(node.isPassword()));
        appendAttribute(xml, "selected", String.valueOf(node.isSelected()));
        appendAttribute(xml, "editable", String.valueOf(node.isEditable()));
        if (Build.VERSION.SDK_INT >= 26) {
            appendAttribute(xml, "hint", textOf(node.getHintText()));
        }
        appendAttribute(
                xml,
                "bounds",
                "[" + rect.left + "," + rect.top + "][" + rect.right + "," + rect.bottom + "]"
        );
        xml.append('>');
        int childCount = node.getChildCount();
        for (int index = 0; index < childCount; index++) {
            AccessibilityNodeInfo child = node.getChild(index);
            if (child == null) {
                continue;
            }
            try {
                appendNodeXml(child, xml, depth + 1, count);
            } finally {
                if (Build.VERSION.SDK_INT < 33) {
                    child.recycle();
                }
            }
        }
        xml.append("</node>");
    }

    private static void appendAttribute(StringBuilder xml, String name, String value) {
        xml.append(' ').append(name).append("=\"").append(xmlEscape(value)).append('"');
    }

    private static String xmlEscape(String value) {
        if (value == null || value.isEmpty()) {
            return "";
        }
        return value
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\"", "&quot;")
                .replace("'", "&apos;");
    }

    private void broadcast(String line) {
        for (Client client : clients) {
            try {
                client.send(line);
            } catch (IOException exc) {
                clients.remove(client);
                client.close();
            }
        }
    }

    private void closeClients() {
        for (Client client : clients) {
            client.close();
        }
        clients.clear();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || clients.isEmpty()) {
            return;
        }
        try {
            outbox.offer(eventToJson(event).toString());
        } catch (Exception exc) {
            Log.w(TAG, "Event serialization failed", exc);
        }
    }

    private JSONObject eventToJson(AccessibilityEvent event) throws Exception {
        JSONObject object = new JSONObject();
        object.put("type", "event");
        object.put("event", eventTypeName(event.getEventType()));
        object.put("eventTime", event.getEventTime());
        object.put("package", textOf(event.getPackageName()));
        object.put("class", textOf(event.getClassName()));
        object.put("text", joinText(event.getText()));
        object.put("contentDescription", textOf(event.getContentDescription()));
        object.put("windowId", event.getWindowId());
        object.put("resourceId", "");
        object.put("bounds", new JSONArray(new int[]{0, 0, 0, 0}));
        object.put("password", false);
        object.put("enabled", true);
        object.put("clickable", false);
        object.put("editable", false);
        object.put("focused", false);
        object.put("checked", false);
        object.put("selected", false);
        object.put("scrollable", false);
        object.put("scrollContainer", "");

        AccessibilityNodeInfo source = null;
        try {
            source = event.getSource();
            if (source != null) {
                String className = textOf(source.getClassName());
                if (!className.isEmpty()) {
                    object.put("class", className);
                }
                String sourceText = textOf(source.getText());
                String eventText = joinText(event.getText());
                boolean textEvent = event.getEventType() == AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED;
                if (!sourceText.isEmpty() && (textEvent || eventText.isEmpty())) {
                    object.put("text", sourceText);
                }
                String desc = textOf(source.getContentDescription());
                if (desc.isEmpty()) {
                    desc = textOf(event.getContentDescription());
                }
                object.put("contentDescription", desc);
                String resourceId = source.getViewIdResourceName();
                object.put("resourceId", resourceId == null ? "" : resourceId);
                Rect rect = new Rect();
                source.getBoundsInScreen(rect);
                object.put(
                        "bounds",
                        new JSONArray(new int[]{rect.left, rect.top, rect.right, rect.bottom})
                );
                object.put("password", source.isPassword());
                object.put("enabled", source.isEnabled());
                object.put("clickable", source.isClickable());
                object.put("editable", source.isEditable());
                object.put("focused", source.isFocused());
                object.put("checked", source.isChecked());
                object.put("selected", source.isSelected());
                object.put("scrollable", source.isScrollable());
                object.put("scrollContainer", scrollContainerKey(source));
            }
        } finally {
            if (source != null && Build.VERSION.SDK_INT < 33) {
                source.recycle();
            }
        }
        return object;
    }

    private static String scrollContainerKey(AccessibilityNodeInfo source) {
        AccessibilityNodeInfo current = source;
        try {
            while (current != null) {
                String className = textOf(current.getClassName()).toLowerCase();
                boolean scrollableClass =
                        className.contains("recyclerview")
                                || className.contains("scrollview")
                                || className.contains("listview")
                                || className.contains("viewpager");
                if (current.isScrollable() || scrollableClass) {
                    String resourceId = current.getViewIdResourceName();
                    if (resourceId != null && !resourceId.isEmpty()) {
                        return resourceId;
                    }
                    Rect rect = new Rect();
                    current.getBoundsInScreen(rect);
                    return textOf(current.getClassName())
                            + "|" + rect.left + "," + rect.top + ","
                            + rect.right + "," + rect.bottom;
                }
                AccessibilityNodeInfo parent = current.getParent();
                if (current != source && Build.VERSION.SDK_INT < 33) {
                    current.recycle();
                }
                current = parent;
            }
        } catch (Exception ignored) {
        } finally {
            if (current != null && current != source && Build.VERSION.SDK_INT < 33) {
                current.recycle();
            }
        }
        return "";
    }

    private static String joinText(List<CharSequence> values) {
        if (values == null || values.isEmpty()) {
            return "";
        }
        StringBuilder builder = new StringBuilder();
        for (CharSequence value : values) {
            String part = textOf(value);
            if (part.isEmpty()) {
                continue;
            }
            if (builder.length() > 0) {
                builder.append(' ');
            }
            builder.append(part);
        }
        return builder.toString();
    }

    private static String textOf(CharSequence value) {
        if (value == null) {
            return "";
        }
        String text = value.toString().trim();
        return text.equalsIgnoreCase("null") ? "" : text;
    }

    private static String eventTypeName(int type) {
        switch (type) {
            case AccessibilityEvent.TYPE_VIEW_CLICKED:
                return "TYPE_VIEW_CLICKED";
            case AccessibilityEvent.TYPE_VIEW_LONG_CLICKED:
                return "TYPE_VIEW_LONG_CLICKED";
            case AccessibilityEvent.TYPE_VIEW_SELECTED:
                return "TYPE_VIEW_SELECTED";
            case AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED:
                return "TYPE_VIEW_TEXT_CHANGED";
            case AccessibilityEvent.TYPE_VIEW_FOCUSED:
                return "TYPE_VIEW_FOCUSED";
            case AccessibilityEvent.TYPE_VIEW_SCROLLED:
                return "TYPE_VIEW_SCROLLED";
            case AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED:
                return "TYPE_WINDOW_STATE_CHANGED";
            case AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED:
                return "TYPE_WINDOW_CONTENT_CHANGED";
            case AccessibilityEvent.TYPE_ANNOUNCEMENT:
                return "TYPE_ANNOUNCEMENT";
            case AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED:
                return "TYPE_NOTIFICATION_STATE_CHANGED";
            default:
                return "TYPE_" + Integer.toHexString(type);
        }
    }

    @Override
    public void onInterrupt() {
        // Служба только передаёт события, прерывать нечего.
    }

    @Override
    public void onDestroy() {
        serverRunning = false;
        writerRunning = false;
        if (writerThread != null) {
            writerThread.interrupt();
        }
        try {
            if (serverSocket != null) {
                serverSocket.close();
            }
        } catch (IOException ignored) {
        }
        closeClients();
        super.onDestroy();
    }
}
