package app.dialremote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.HapticFeedbackConstants;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * Shows the Dial Remote page (bundled from /web) in a WebView and gives it
 * window.AndroidHid, a bridge to the Bluetooth keyboard/mouse in {@link HidRemote}.
 */
public class MainActivity extends Activity {
    private static final int REQ_PERMS = 1;

    private WebView web;
    private HidRemote hid;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.rgb(10, 11, 13));
        getWindow().setNavigationBarColor(Color.rgb(19, 20, 23));

        hid = new HidRemote(this, this::pushState);

        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(10, 11, 13));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new WebViewClient());
        web.addJavascriptInterface(new Bridge(), "AndroidHid");
        web.loadUrl("file:///android_asset/index.html");
        setContentView(web);

        if (hasPerms()) hid.start();
        else askPerms();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (hasPerms()) hid.start();
        pushState();
    }

    @Override
    protected void onDestroy() {
        hid.stop();
        if (web != null) web.destroy();
        super.onDestroy();
    }

    /** Back closes open panels first; at the dial it sends the app to the background so the link stays up. */
    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        web.evaluateJavascript("window.onAndroidBack?window.onAndroidBack():false", v -> {
            if (!"true".equals(v)) moveTaskToBack(true);
        });
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (hasPerms()) hid.start();
        pushState();
    }

    private boolean hasPerms() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return true;
        return checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
    }

    private void askPerms() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            requestPermissions(new String[]{
                    Manifest.permission.BLUETOOTH_CONNECT,
                    Manifest.permission.BLUETOOTH_ADVERTISE}, REQ_PERMS);
        }
    }

    private void pushState() {
        final String json = hid.statusJson(hasPerms());
        runOnUiThread(() -> {
            if (web != null) web.evaluateJavascript("window.hidEvent&&window.hidEvent(" + json + ")", null);
        });
    }

    private void open(Intent i) {
        try {
            startActivity(i);
        } catch (Exception ignored) {
            // no screen for it on this phone, or permission missing
        }
    }

    /** Everything the page can call. Methods run on a background thread. */
    public class Bridge {
        @JavascriptInterface
        public String status() {
            if (hasPerms()) hid.start();
            return hid.statusJson(hasPerms());
        }

        @JavascriptInterface
        public String devices() {
            return hid.devicesJson();
        }

        @JavascriptInterface
        public void start() {
            if (hasPerms()) hid.start();
        }

        @JavascriptInterface
        public void connect(String address) {
            hid.connect(address);
        }

        @JavascriptInterface
        public void disconnect() {
            hid.disconnect();
        }

        @JavascriptInterface
        public void key(int mod, int code) {
            hid.key(mod, code);
        }

        @JavascriptInterface
        public void keys(String json) {
            hid.keys(json);
        }

        @JavascriptInterface
        public void pause(int ms) {
            hid.pause(ms);
        }

        @JavascriptInterface
        public void mouseMove(int dx, int dy) {
            hid.mouseMove(dx, dy);
        }

        @JavascriptInterface
        public void mouseButton(int button, int action) {
            hid.mouseButton(button, action);
        }

        @JavascriptInterface
        public void scroll(int wheel, int pan) {
            hid.scroll(wheel, pan);
        }

        @JavascriptInterface
        public void consumer(int usage) {
            hid.consumer(usage);
        }

        @JavascriptInterface
        public void system(int bits) {
            hid.system(bits);
        }

        /** 0 = detent tick, 1 = strong tick, 2 = confirm. */
        @JavascriptInterface
        public void haptic(int kind) {
            final int c = kind == 0 ? HapticFeedbackConstants.CLOCK_TICK
                    : kind == 1 ? HapticFeedbackConstants.KEYBOARD_TAP
                    : Build.VERSION.SDK_INT >= Build.VERSION_CODES.R ? HapticFeedbackConstants.CONFIRM
                    : HapticFeedbackConstants.LONG_PRESS;
            runOnUiThread(() -> {
                if (web != null) web.performHapticFeedback(c);
            });
        }

        @JavascriptInterface
        public void keepAwake(boolean on) {
            runOnUiThread(() -> {
                if (on) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            });
        }

        @JavascriptInterface
        public void pairNew() {
            runOnUiThread(() -> {
                if (!hasPerms()) {
                    askPerms();
                    return;
                }
                Intent i = new Intent(BluetoothAdapter.ACTION_REQUEST_DISCOVERABLE);
                i.putExtra(BluetoothAdapter.EXTRA_DISCOVERABLE_DURATION, 120);
                open(i);
            });
        }

        @JavascriptInterface
        public void openBtSettings() {
            runOnUiThread(() -> open(new Intent(Settings.ACTION_BLUETOOTH_SETTINGS)));
        }

        @JavascriptInterface
        public void enableBt() {
            runOnUiThread(() -> {
                if (!hasPerms()) {
                    askPerms();
                    return;
                }
                open(new Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE));
            });
        }

        @JavascriptInterface
        public void requestPerms() {
            runOnUiThread(MainActivity.this::askPerms);
        }
    }
}
