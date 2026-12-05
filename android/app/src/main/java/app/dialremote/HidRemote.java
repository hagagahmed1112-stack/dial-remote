package app.dialremote;

import android.annotation.SuppressLint;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothClass;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothHidDevice;
import android.bluetooth.BluetoothHidDeviceAppSdpSettings;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * Turns the phone into a Bluetooth HID device: keyboard + mouse + media keys + power keys.
 * Any computer, tablet or TV that accepts a Bluetooth keyboard/mouse can be controlled,
 * with nothing installed on it.
 */
@SuppressLint("MissingPermission")
public class HidRemote {

    /** Called (on any thread) whenever the connection state changes. */
    public interface Listener {
        void onState();
    }

    static final int ID_KEYBOARD = 1, ID_MOUSE = 2, ID_CONSUMER = 3, ID_SYSTEM = 4;
    private static final int KEY_MS = 12;

    /** Report map: 1 = keyboard, 2 = mouse with wheel + horizontal pan, 3 = consumer (media), 4 = system power. */
    static final byte[] DESCRIPTOR = bytes(
            // Keyboard
            0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x85, ID_KEYBOARD,
            0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
            0x75, 0x01, 0x95, 0x08, 0x81, 0x02,             // modifier byte
            0x95, 0x01, 0x75, 0x08, 0x81, 0x01,             // reserved byte
            0x95, 0x05, 0x75, 0x01, 0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02, // LEDs
            0x95, 0x01, 0x75, 0x03, 0x91, 0x01,             // LED padding
            0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
            0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, // 6 key codes
            0xC0,
            // Mouse
            0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x85, ID_MOUSE,
            0x09, 0x01, 0xA1, 0x00,
            0x05, 0x09, 0x19, 0x01, 0x29, 0x03, 0x15, 0x00, 0x25, 0x01,
            0x95, 0x03, 0x75, 0x01, 0x81, 0x02,             // 3 buttons
            0x95, 0x01, 0x75, 0x05, 0x81, 0x03,             // padding
            0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x09, 0x38,
            0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x03, 0x81, 0x06, // X, Y, wheel
            0x05, 0x0C, 0x0A, 0x38, 0x02,
            0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x01, 0x81, 0x06, // AC Pan
            0xC0, 0xC0,
            // Consumer control (volume, media, Home/Back)
            0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01, 0x85, ID_CONSUMER,
            0x15, 0x00, 0x26, 0xFF, 0x03, 0x19, 0x00, 0x2A, 0xFF, 0x03,
            0x75, 0x10, 0x95, 0x01, 0x81, 0x00,
            0xC0,
            // System control (power down, sleep, wake)
            0x05, 0x01, 0x09, 0x80, 0xA1, 0x01, 0x85, ID_SYSTEM,
            0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x03,
            0x09, 0x81, 0x09, 0x82, 0x09, 0x83, 0x81, 0x02,
            0x95, 0x01, 0x75, 0x05, 0x81, 0x03,
            0xC0
    );

    private final Context ctx;
    private final Listener listener;
    private final BluetoothAdapter adapter;
    private final ExecutorService callbacks = Executors.newSingleThreadExecutor();
    private final ExecutorService tx = Executors.newSingleThreadExecutor();
    private final ScheduledExecutorService timers = Executors.newSingleThreadScheduledExecutor();

    private volatile BluetoothHidDevice hid;
    private volatile BluetoothDevice host;
    private volatile String state = "off"; // off | starting | ready | connecting | connected | unsupported
    private volatile boolean proxyRequested;
    private volatile boolean registered;
    private volatile int buttons;

    private final Object moveLock = new Object();
    private int pendX, pendY, pendWheel, pendPan;
    private boolean moveScheduled;

    public HidRemote(Context context, Listener listener) {
        this.ctx = context.getApplicationContext();
        this.listener = listener;
        BluetoothManager bm = (BluetoothManager) context.getSystemService(Context.BLUETOOTH_SERVICE);
        this.adapter = bm != null ? bm.getAdapter() : null;
        if (adapter == null) state = "unsupported";
    }

    // ------------------------------------------------------------------ lifecycle

    /** Safe to call often: it only does work when something is missing. */
    public synchronized void start() {
        if (adapter == null) {
            setState("unsupported", false);
            return;
        }
        if (!btOn()) {
            setState("off", false);
            return;
        }
        if (hid != null) {
            if (!registered) register();
            return;
        }
        if (proxyRequested) return;
        proxyRequested = true;
        setState("starting", false);
        boolean ok;
        try {
            ok = adapter.getProfileProxy(ctx, serviceListener, BluetoothProfile.HID_DEVICE);
        } catch (SecurityException e) {
            proxyRequested = false;
            setState("off", false);
            return;
        }
        if (!ok) {
            proxyRequested = false;
            setState("unsupported", false);
        }
    }

    public void stop() {
        BluetoothHidDevice h = hid;
        if (h != null) {
            try {
                BluetoothDevice d = host;
                if (d != null) h.disconnect(d);
                h.unregisterApp();
            } catch (SecurityException ignored) {
            }
            try {
                adapter.closeProfileProxy(BluetoothProfile.HID_DEVICE, h);
            } catch (Exception ignored) {
            }
        }
        hid = null;
        host = null;
        registered = false;
        proxyRequested = false;
        tx.shutdownNow();
        callbacks.shutdownNow();
        timers.shutdownNow();
    }

    private final BluetoothProfile.ServiceListener serviceListener = new BluetoothProfile.ServiceListener() {
        @Override
        public void onServiceConnected(int profile, BluetoothProfile proxy) {
            if (profile != BluetoothProfile.HID_DEVICE) return;
            hid = (BluetoothHidDevice) proxy;
            register();
        }

        @Override
        public void onServiceDisconnected(int profile) {
            if (profile != BluetoothProfile.HID_DEVICE) return;
            hid = null;
            host = null;
            registered = false;
            proxyRequested = false;
            setState("off", true);
        }
    };

    private void register() {
        BluetoothHidDevice h = hid;
        if (h == null) return;
        BluetoothHidDeviceAppSdpSettings sdp = new BluetoothHidDeviceAppSdpSettings(
                "Dial Remote", "Keyboard, mouse and media remote", "Dial Remote",
                BluetoothHidDevice.SUBCLASS1_COMBO, DESCRIPTOR);
        boolean ok;
        try {
            ok = h.registerApp(sdp, null, null, callbacks, callback);
        } catch (SecurityException e) {
            ok = false;
        }
        if (!ok) setState("unsupported", true);
    }

    private final BluetoothHidDevice.Callback callback = new BluetoothHidDevice.Callback() {
        @Override
        public void onAppStatusChanged(BluetoothDevice pluggedDevice, boolean isRegistered) {
            registered = isRegistered;
            if (!isRegistered) {
                host = null;
                setState("off", true);
                return;
            }
            setState(host != null ? "connected" : "ready", true);
            BluetoothHidDevice h = hid;
            if (pluggedDevice != null && host == null && h != null) {
                try {
                    h.connect(pluggedDevice);
                } catch (SecurityException ignored) {
                }
            }
        }

        @Override
        public void onConnectionStateChanged(BluetoothDevice device, int newState) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                host = device;
                buttons = 0;
                setState("connected", true);
            } else if (newState == BluetoothProfile.STATE_CONNECTING) {
                setState("connecting", true);
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                BluetoothDevice h = host;
                if (h == null || device == null || h.getAddress().equals(device.getAddress())) host = null;
                setState(host != null ? "connected" : registered ? "ready" : "off", true);
            }
        }

        @Override
        public void onGetReport(BluetoothDevice device, byte type, byte id, int bufferSize) {
            BluetoothHidDevice h = hid;
            if (h == null) return;
            int len = id == ID_KEYBOARD ? 8 : id == ID_MOUSE ? 5 : id == ID_CONSUMER ? 2 : id == ID_SYSTEM ? 1 : 0;
            try {
                if (len == 0) h.reportError(device, BluetoothHidDevice.ERROR_RSP_INVALID_RPT_ID);
                else h.replyReport(device, type, id, new byte[len]);
            } catch (SecurityException ignored) {
            }
        }

        @Override
        public void onSetReport(BluetoothDevice device, byte type, byte id, byte[] data) {
            BluetoothHidDevice h = hid;
            if (h == null) return;
            try {
                h.reportError(device, BluetoothHidDevice.ERROR_RSP_SUCCESS);
            } catch (SecurityException ignored) {
            }
        }

        @Override
        public void onVirtualCableUnplug(BluetoothDevice device) {
            host = null;
            setState(registered ? "ready" : "off", true);
        }
    };

    // ------------------------------------------------------------------ connection

    public void connect(String address) {
        BluetoothHidDevice h = hid;
        if (h == null || adapter == null || address == null) return;
        try {
            BluetoothDevice d = adapter.getRemoteDevice(address);
            BluetoothDevice cur = host;
            if (cur != null && !cur.getAddress().equals(address)) h.disconnect(cur);
            setState("connecting", true);
            if (!h.connect(d)) {
                settleAfterConnect();
                return;
            }
        } catch (IllegalArgumentException | SecurityException e) {
            settleAfterConnect();
            return;
        }
        // if the device never answers, fall back to "ready" instead of spinning forever
        try {
            timers.schedule(() -> {
                if ("connecting".equals(state)) settleAfterConnect();
            }, 15, TimeUnit.SECONDS);
        } catch (Exception ignored) {
        }
    }

    private void settleAfterConnect() {
        setState(host != null ? "connected" : registered ? "ready" : "off", true);
    }

    public void disconnect() {
        BluetoothHidDevice h = hid;
        BluetoothDevice d = host;
        if (h == null || d == null) return;
        try {
            h.disconnect(d);
        } catch (SecurityException ignored) {
        }
    }

    // ------------------------------------------------------------------ status for the page

    public String statusJson(boolean permission) {
        JSONObject o = new JSONObject();
        try {
            o.put("bt", adapter == null ? "none" : btOn() ? "on" : "off");
            o.put("state", state);
            o.put("perm", permission);
            BluetoothDevice d = host;
            o.put("host", d != null && "connected".equals(state) ? deviceJson(d) : JSONObject.NULL);
        } catch (JSONException ignored) {
        }
        return o.toString();
    }

    public String devicesJson() {
        JSONArray a = new JSONArray();
        if (adapter == null) return a.toString();
        try {
            Set<BluetoothDevice> bonded = adapter.getBondedDevices();
            if (bonded != null) {
                for (BluetoothDevice d : bonded) a.put(deviceJson(d));
            }
        } catch (SecurityException ignored) {
        }
        return a.toString();
    }

    private JSONObject deviceJson(BluetoothDevice d) {
        JSONObject o = new JSONObject();
        try {
            String name = null;
            try {
                name = d.getName();
            } catch (SecurityException ignored) {
            }
            int major = 0x1F00;
            try {
                BluetoothClass c = d.getBluetoothClass();
                if (c != null) major = c.getMajorDeviceClass();
            } catch (SecurityException ignored) {
            }
            o.put("name", name != null ? name : "");
            o.put("address", d.getAddress());
            o.put("major", major);
        } catch (JSONException ignored) {
        }
        return o;
    }

    // ------------------------------------------------------------------ input reports

    /** One key press + release. mod = modifier bits (1 ctrl, 2 shift, 4 alt, 8 GUI), code = HID usage. */
    public void key(final int mod, final int code) {
        post(() -> tap(mod, code));
    }

    /** JSON array of [mod, code] pairs, typed in order. */
    public void keys(String json) {
        final int[][] list;
        try {
            JSONArray a = new JSONArray(json);
            list = new int[a.length()][];
            for (int i = 0; i < a.length(); i++) {
                JSONArray k = a.getJSONArray(i);
                list[i] = new int[]{k.getInt(0), k.getInt(1)};
            }
        } catch (JSONException e) {
            return;
        }
        post(() -> {
            for (int[] k : list) tap(k[0], k[1]);
        });
    }

    /** Waits inside the send queue, so shortcut sequences keep their timing. */
    public void pause(final int ms) {
        post(() -> sleep(Math.max(0, Math.min(ms, 5000))));
    }

    public void consumer(final int usage) {
        post(() -> {
            send(ID_CONSUMER, new byte[]{(byte) (usage & 0xFF), (byte) ((usage >> 8) & 0xFF)});
            sleep(40);
            send(ID_CONSUMER, new byte[2]);
            sleep(10);
        });
    }

    /** bits: 1 = power down, 2 = sleep, 4 = wake up. */
    public void system(final int bits) {
        post(() -> {
            send(ID_SYSTEM, new byte[]{(byte) bits});
            sleep(60);
            send(ID_SYSTEM, new byte[1]);
            sleep(10);
        });
    }

    /** b: 0 left, 1 right, 2 middle. act: 0 click, 1 press, 2 release. */
    public void mouseButton(final int b, final int act) {
        if (b < 0 || b > 2) return;
        final int bit = 1 << b;
        post(() -> {
            if (act == 0) {
                buttons |= bit;
                mouse(0, 0, 0, 0);
                sleep(25);
                buttons &= ~bit;
                mouse(0, 0, 0, 0);
            } else if (act == 1) {
                buttons |= bit;
                mouse(0, 0, 0, 0);
            } else {
                buttons &= ~bit;
                mouse(0, 0, 0, 0);
            }
        });
    }

    /** Moves are added up and sent in one go, so a fast finger never builds a backlog. */
    public void mouseMove(int dx, int dy) {
        synchronized (moveLock) {
            pendX += dx;
            pendY += dy;
            if (moveScheduled) return;
            moveScheduled = true;
        }
        post(this::flushMouse);
    }

    /** wheel > 0 scrolls up, pan > 0 scrolls right (in wheel notches). */
    public void scroll(int wheel, int pan) {
        synchronized (moveLock) {
            pendWheel += wheel;
            pendPan += pan;
            if (moveScheduled) return;
            moveScheduled = true;
        }
        post(this::flushMouse);
    }

    private void flushMouse() {
        int dx, dy, w, p;
        synchronized (moveLock) {
            dx = pendX;
            dy = pendY;
            w = pendWheel;
            p = pendPan;
            pendX = pendY = pendWheel = pendPan = 0;
            moveScheduled = false;
        }
        while (dx != 0 || dy != 0 || w != 0 || p != 0) {
            int sx = clamp(dx), sy = clamp(dy), sw = clamp(w), sp = clamp(p);
            dx -= sx;
            dy -= sy;
            w -= sw;
            p -= sp;
            mouse(sx, sy, sw, sp);
        }
    }

    // ------------------------------------------------------------------ helpers

    private void tap(int mod, int code) {
        send(ID_KEYBOARD, new byte[]{(byte) mod, 0, (byte) code, 0, 0, 0, 0, 0});
        sleep(KEY_MS);
        send(ID_KEYBOARD, new byte[8]);
        sleep(KEY_MS);
    }

    private void mouse(int dx, int dy, int wheel, int pan) {
        send(ID_MOUSE, new byte[]{(byte) buttons, (byte) dx, (byte) dy, (byte) wheel, (byte) pan});
    }

    private void send(int id, byte[] data) {
        BluetoothHidDevice h = hid;
        BluetoothDevice d = host;
        if (h == null || d == null) return;
        try {
            h.sendReport(d, id, data);
        } catch (SecurityException ignored) {
        }
    }

    private void post(Runnable r) {
        try {
            tx.execute(r);
        } catch (Exception ignored) {
            // queue closed while the app is shutting down
        }
    }

    private boolean btOn() {
        try {
            return adapter != null && adapter.isEnabled();
        } catch (SecurityException e) {
            return false;
        }
    }

    private void setState(String s, boolean always) {
        boolean changed = !s.equals(state);
        state = s;
        if (changed || always) listener.onState();
    }

    private static int clamp(int v) {
        return Math.max(-127, Math.min(127, v));
    }

    private static void sleep(int ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static byte[] bytes(int... v) {
        byte[] out = new byte[v.length];
        for (int i = 0; i < v.length; i++) out[i] = (byte) v[i];
        return out;
    }
}
