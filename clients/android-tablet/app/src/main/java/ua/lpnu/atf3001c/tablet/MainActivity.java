package ua.lpnu.atf3001c.tablet;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ArrayAdapter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Spinner;
import android.widget.TextView;
import android.window.OnBackInvokedDispatcher;

/**
 * Full-screen kiosk wrapper for one cockpit screen of the AT-F3001C complex on a tablet.
 * The screens themselves are the web clients served by the gateway (PFD, ND, engine, standby
 * instruments, AI Copilot, student page); this app only opens the chosen one full screen, keeps
 * the display on and reconnects when the server is unreachable. Back opens the settings.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "atf3001c";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_SCREEN = "screen";
    private static final String KEY_DEVICE = "device";
    private static final long RETRY_DELAY_MS = 3000;

    /** Screen ids understood by the web client, with the labels shown in the settings. */
    private static final String[] SCREEN_IDS = {"pfd", "nd", "engine", "standby", "copilot", "student", "all"};
    private static final String[] SCREEN_LABELS = {
            "PFD", "ND (карта)", "Двигун (EIS)", "Резервні прилади", "AI Copilot", "Сторінка курсанта", "Усі панелі"
    };

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WebView webView;
    private Uri serverUri;
    private boolean showingError;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.BLACK);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true); // the web client keeps the device name and token in localStorage
        ws.setMediaPlaybackRequiresUserGesture(false); // audio alerts of the panel
        ws.setCacheMode(WebSettings.LOAD_DEFAULT);
        webView.setWebViewClient(new ScreenClient());
        setContentView(webView);
        enterImmersive();

        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::showSettings);
        }

        if (prefs().getString(KEY_SERVER, "").isEmpty()) {
            showSettings();
        } else {
            loadScreen();
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        showSettings(); // API < 33; on 33+ the OnBackInvokedCallback above handles Back
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) enterImmersive();
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        webView.destroy();
        super.onDestroy();
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    @SuppressWarnings("deprecation")
    private void enterImmersive() {
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE);
        }
    }

    /** Validates "http(s)://host[:port]" and returns it without a trailing path, or null. */
    static Uri parseServer(String text) {
        if (text == null) return null;
        Uri uri = Uri.parse(text.trim());
        String scheme = uri.getScheme();
        if (scheme == null || !(scheme.equals("http") || scheme.equals("https"))) return null;
        if (uri.getHost() == null || uri.getHost().isEmpty()) return null;
        return new Uri.Builder().scheme(scheme).encodedAuthority(uri.getEncodedAuthority()).build();
    }

    static String screenUrl(Uri server, String screen, String device) {
        Uri.Builder b = server.buildUpon();
        if ("student".equals(screen)) {
            b.appendPath("student");
        } else {
            b.appendQueryParameter("view", screen);
        }
        if (device != null && !device.isEmpty()) b.appendQueryParameter("device", device);
        if (!"student".equals(screen)) b.encodedFragment(screen);
        return b.build().toString();
    }

    private void loadScreen() {
        SharedPreferences p = prefs();
        serverUri = parseServer(p.getString(KEY_SERVER, ""));
        if (serverUri == null) {
            showSettings();
            return;
        }
        handler.removeCallbacksAndMessages(null);
        showingError = false;
        webView.loadUrl(screenUrl(serverUri, p.getString(KEY_SCREEN, "pfd"), p.getString(KEY_DEVICE, "")));
    }

    private void showSettings() {
        SharedPreferences p = prefs();
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(pad, pad, pad, 0);

        TextView serverLabel = new TextView(this);
        serverLabel.setText("Адреса сервера (шлюзу)");
        EditText server = new EditText(this);
        server.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        server.setHint("http://192.168.1.10:8000");
        server.setText(p.getString(KEY_SERVER, ""));

        TextView screenLabel = new TextView(this);
        screenLabel.setText("Екран");
        Spinner screen = new Spinner(this);
        screen.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, SCREEN_LABELS));
        String current = p.getString(KEY_SCREEN, "pfd");
        for (int i = 0; i < SCREEN_IDS.length; i++) {
            if (SCREEN_IDS[i].equals(current)) screen.setSelection(i);
        }

        TextView deviceLabel = new TextView(this);
        deviceLabel.setText("Назва пристрою (для замірів затримки)");
        EditText device = new EditText(this);
        device.setInputType(InputType.TYPE_CLASS_TEXT);
        device.setHint("Планшет 1");
        device.setText(p.getString(KEY_DEVICE, ""));

        form.addView(serverLabel);
        form.addView(server);
        form.addView(screenLabel);
        form.addView(screen);
        form.addView(deviceLabel);
        form.addView(device);

        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle("Налаштування планшета AT-F3001C")
                .setView(form)
                .setPositiveButton("Відкрити", null)
                .setNegativeButton("Скасувати", (d, w) -> {
                    if (serverUri == null) finish(); // nothing configured yet: leave the app
                })
                .setCancelable(serverUri != null)
                .create();
        dialog.setOnShowListener(d -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            Uri parsed = parseServer(server.getText().toString());
            if (parsed == null) {
                server.setError("Потрібна адреса виду http://IP:8000");
                return;
            }
            p.edit()
                    .putString(KEY_SERVER, parsed.toString())
                    .putString(KEY_SCREEN, SCREEN_IDS[screen.getSelectedItemPosition()])
                    .putString(KEY_DEVICE, device.getText().toString().trim())
                    .apply();
            dialog.dismiss();
            loadScreen();
        }));
        dialog.show();
    }

    private void showErrorAndRetry(String description) {
        if (showingError) return;
        showingError = true;
        String html = "<html><body style='background:#000;color:#f59e0b;font-family:sans-serif;"
                + "display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center'>"
                + "<div><h2>Немає зв'язку з сервером комплексу</h2><p>" + escape(serverUri.toString()) + "</p>"
                + "<p style='color:#94a3b8'>" + escape(description) + "</p>"
                + "<p style='color:#94a3b8'>Повторна спроба кожні 3 с. Назад — налаштування.</p></div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
        handler.postDelayed(this::loadScreen, RETRY_DELAY_MS);
    }

    private static String escape(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
    }

    private class ScreenClient extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri target = request.getUrl();
            // Stay on the complex's server; links elsewhere are not opened inside the kiosk.
            boolean sameServer = serverUri != null
                    && serverUri.getScheme().equals(target.getScheme())
                    && serverUri.getEncodedAuthority().equals(target.getEncodedAuthority());
            return !sameServer;
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) {
                showErrorAndRetry(error.getDescription().toString());
            }
        }
    }
}
