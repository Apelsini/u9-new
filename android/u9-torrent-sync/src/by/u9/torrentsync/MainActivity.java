package by.u9.torrentsync;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

public final class MainActivity extends Activity {
    private Store store;
    private View loginForm;
    private View statusPanel;
    private EditText server;
    private EditText username;
    private EditText password;
    private CheckBox unmetered;
    private CheckBox unmeteredRunning;
    private Button signIn;
    private Button battery;
    private TextView account;
    private TextView status;
    private ProgressBar progress;

    private final SharedPreferences.OnSharedPreferenceChangeListener statusListener =
            (prefs, key) -> runOnUiThread(this::renderStatus);

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        store = new Store(this);

        loginForm = findViewById(R.id.login_form);
        statusPanel = findViewById(R.id.status_panel);
        server = findViewById(R.id.server);
        username = findViewById(R.id.username);
        password = findViewById(R.id.password);
        unmetered = findViewById(R.id.unmetered);
        unmeteredRunning = findViewById(R.id.unmetered_running);
        signIn = findViewById(R.id.sign_in);
        battery = findViewById(R.id.battery);
        account = findViewById(R.id.account);
        status = findViewById(R.id.status);
        progress = findViewById(R.id.progress);

        server.setText(store.server());
        username.setText(store.username());
        unmetered.setChecked(store.unmeteredOnly());

        signIn.setOnClickListener(v -> signIn());
        password.setOnEditorActionListener((v, actionId, event) -> {
            signIn();
            return true;
        });
        findViewById(R.id.sync_now).setOnClickListener(v -> SyncService.start(this, SyncService.ACTION_SYNC_NOW));
        findViewById(R.id.sign_out).setOnClickListener(v -> {
            store.signOut();
            stopService(new Intent(this, SyncService.class));
            password.setText("");
            render();
        });
        unmeteredRunning.setOnCheckedChangeListener((v, checked) -> {
            store.setUnmeteredOnly(checked);
            if (!checked) SyncService.start(this, SyncService.ACTION_SYNC_NOW);
        });
        battery.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception e) {
                startActivity(new Intent(Settings.ACTION_SETTINGS));
            }
        });

        render();
        if (store.hasCredentials()) SyncService.start(this, null);
    }

    @Override
    protected void onResume() {
        super.onResume();
        store.prefs().registerOnSharedPreferenceChangeListener(statusListener);
        render();
    }

    @Override
    protected void onPause() {
        store.prefs().unregisterOnSharedPreferenceChangeListener(statusListener);
        super.onPause();
    }

    private void render() {
        boolean signedIn = store.hasCredentials();
        loginForm.setVisibility(signedIn ? View.GONE : View.VISIBLE);
        statusPanel.setVisibility(signedIn ? View.VISIBLE : View.GONE);
        if (signedIn) {
            account.setText(getString(R.string.signed_in_as, store.username() + " @ " + store.server()));
            unmeteredRunning.setChecked(store.unmeteredOnly());
            PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
            boolean unrestricted = power != null && power.isIgnoringBatteryOptimizations(getPackageName());
            battery.setVisibility(unrestricted ? View.GONE : View.VISIBLE);
        }
        renderStatus();
    }

    private void renderStatus() {
        if (!store.hasCredentials()) {
            if (statusPanel.getVisibility() == View.VISIBLE) render();
            String text = store.status();
            if (!text.isEmpty() && loginForm.getVisibility() == View.VISIBLE) {
                Toast.makeText(this, text, Toast.LENGTH_LONG).show();
                store.setStatus("", -1);
            }
            return;
        }
        String text = store.status();
        status.setText(text.isEmpty() ? "Первая проверка…" : text);
        int permille = store.progress();
        progress.setVisibility(permille >= 0 ? View.VISIBLE : View.GONE);
        if (permille >= 0) progress.setProgress(permille);
    }

    private void signIn() {
        String serverUrl = server.getText().toString().trim();
        String user = username.getText().toString().trim();
        String pass = password.getText().toString();
        if (serverUrl.isEmpty() || user.isEmpty() || pass.isEmpty()) {
            Toast.makeText(this, R.string.error_fields, Toast.LENGTH_LONG).show();
            return;
        }
        if (!serverUrl.startsWith("https://")) {
            Toast.makeText(this, R.string.error_https, Toast.LENGTH_LONG).show();
            return;
        }
        boolean unmeteredOnly = unmetered.isChecked();
        signIn.setEnabled(false);
        signIn.setText(R.string.signing_in);
        new Thread(() -> {
            String error = null;
            try {
                new Api(serverUrl, user, pass).getJson(Api.PING);
                store.saveCredentials(serverUrl, user, pass, unmeteredOnly);
            } catch (Api.HttpError e) {
                if (e.code == 401) error = getString(R.string.error_credentials);
                else if (e.code == 403) error = getString(R.string.error_forbidden);
                else if (e.code == 429) error = getString(R.string.error_throttled);
                else error = getString(R.string.error_network, "HTTP " + e.code);
            } catch (Exception e) {
                error = getString(R.string.error_network, String.valueOf(e.getMessage()));
            }
            String finalError = error;
            runOnUiThread(() -> {
                signIn.setEnabled(true);
                signIn.setText(R.string.sign_in);
                if (finalError != null) {
                    Toast.makeText(this, finalError, Toast.LENGTH_LONG).show();
                    return;
                }
                password.setText("");
                store.setStatus("", -1);
                requestRuntimePermissions();
                SyncService.start(this, null);
                render();
            });
        }).start();
    }

    private void requestRuntimePermissions() {
        List<String> needed = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        if (Build.VERSION.SDK_INT < 29
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
        }
        if (!needed.isEmpty()) requestPermissions(needed.toArray(new String[0]), 1);
    }
}
