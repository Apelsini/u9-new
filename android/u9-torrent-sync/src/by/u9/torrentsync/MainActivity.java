package by.u9.torrentsync;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.UriPermission;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.DocumentsContract;
import android.provider.Settings;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.github.angads25.filepicker.model.DialogConfigs;
import com.github.angads25.filepicker.model.DialogProperties;
import com.github.angads25.filepicker.view.FilePickerDialog;

import java.io.File;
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
    private TextView targetFolder;
    private TextView logView;
    private ScrollView logScroll;
    private String shownLog = "";

    private static final int REQUEST_FOLDER = 2;
    private static final int REQUEST_RESERVE_FILE = 3;
    private static final int REQUEST_STORAGE = 4;
    private static final long LOG_REFRESH_MS = 1_000;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable logRefresher = new Runnable() {
        @Override
        public void run() {
            renderLog();
            handler.postDelayed(this, LOG_REFRESH_MS);
        }
    };

    private final SharedPreferences.OnSharedPreferenceChangeListener statusListener =
            (prefs, key) -> runOnUiThread(this::renderStatus);

    @Override
    protected void attachBaseContext(Context base) {
        super.attachBaseContext(Lang.wrap(base));
    }

    private void chooseLanguage(String code) {
        if (code.equals(Lang.active(this))) return;
        store.setLanguage(code);
        recreate();
    }

    private void renderLanguage() {
        boolean russian = Lang.RU.equals(Lang.active(this));
        styleLanguageButton(findViewById(R.id.lang_ru), russian);
        styleLanguageButton(findViewById(R.id.lang_en), !russian);
    }

    private void styleLanguageButton(Button button, boolean selected) {
        button.setBackgroundTintList(ColorStateList.valueOf(getColor(selected ? R.color.brand : R.color.muted_button)));
        button.setTextColor(getColor(selected ? android.R.color.white : R.color.ink));
        button.setTypeface(null, selected ? Typeface.BOLD : Typeface.NORMAL);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        store = new Store(this);
        EventLog.init(this);

        loginForm = findViewById(R.id.login_form);
        targetFolder = findViewById(R.id.target_folder);
        logView = findViewById(R.id.log);
        logScroll = findViewById(R.id.log_scroll);
        logScroll.setOnTouchListener((v, event) -> {
            v.getParent().requestDisallowInterceptTouchEvent(true);
            return false;
        });
        findViewById(R.id.choose_folder).setOnClickListener(v -> chooseFolder());
        findViewById(R.id.lang_ru).setOnClickListener(v -> chooseLanguage(Lang.RU));
        findViewById(R.id.lang_en).setOnClickListener(v -> chooseLanguage(Lang.EN));
        renderLanguage();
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
        if (store.hasCredentials()) {
            requestRuntimePermissions();
            SyncService.start(this, null);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        store.prefs().registerOnSharedPreferenceChangeListener(statusListener);
        render();
        handler.post(logRefresher);
    }

    @Override
    protected void onPause() {
        handler.removeCallbacks(logRefresher);
        store.prefs().unregisterOnSharedPreferenceChangeListener(statusListener);
        super.onPause();
    }

    /** Opens the built-in folder browser; the system chooser is only the fallback when storage access cannot be granted. */
    private void chooseFolder() {
        if (Build.VERSION.SDK_INT >= 30) {
            if (!Environment.isExternalStorageManager()) {
                if (!requestAllFilesAccess()) chooseFolderSystem();
                return;
            }
        } else if (Build.VERSION.SDK_INT >= 23
                && checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE}, REQUEST_STORAGE);
            return;
        }
        showFolderBrowser();
    }

    private void showFolderBrowser() {
        File start = Environment.getExternalStorageDirectory();
        File storageRoot = new File("/storage");
        DialogProperties properties = new DialogProperties();
        properties.selection_mode = DialogConfigs.SINGLE_MODE;
        properties.selection_type = DialogConfigs.DIR_SELECT;
        properties.root = storageRoot.canRead() ? storageRoot : start;
        properties.error_dir = start;
        String saved = store.targetPath();
        File offset = saved != null ? PathTarget.directory(saved) : start;
        properties.offset = offset.isDirectory() ? offset : start;
        properties.extensions = null;
        FilePickerDialog dialog = new FilePickerDialog(this, properties);
        dialog.setTitle(getString(R.string.pick_folder_title));
        dialog.setPositiveBtnName(getString(R.string.pick_folder_select));
        dialog.setNegativeBtnName(getString(R.string.pick_folder_cancel));
        dialog.setDialogSelectionListener(paths -> {
            String target = paths.length > 0 ? PathTarget.fromTypedText(paths[0] + "/") : null;
            if (target == null) {
                Toast.makeText(this, R.string.pick_folder_bad, Toast.LENGTH_LONG).show();
                return;
            }
            applyPathTarget(target);
        });
        dialog.show();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQUEST_STORAGE) return;
        if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            showFolderBrowser();
        } else {
            chooseFolderSystem();
        }
    }

    private void chooseFolderSystem() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
        try {
            startActivityForResult(intent, REQUEST_FOLDER);
        } catch (Exception e) {
            EventLog.add(getString(R.string.log_system_chooser_missing, String.valueOf(e.getMessage())));
            showFallbackChooser();
        }
    }

    /** Devices without a folder chooser: find the folder from a saved placeholder file, or take a typed path. */
    private void showFallbackChooser() {
        new AlertDialog.Builder(this)
                .setTitle(R.string.fallback_title)
                .setMessage(R.string.fallback_message)
                .setPositiveButton(R.string.fallback_reserve, (d, w) -> saveReserveFile())
                .setNeutralButton(R.string.fallback_path, (d, w) -> askPath())
                .setNegativeButton(R.string.cancel, null)
                .show();
    }

    private void saveReserveFile() {
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE)
                .setType("text/plain")
                .putExtra(Intent.EXTRA_TITLE, "reserve.txt");
        try {
            startActivityForResult(intent, REQUEST_RESERVE_FILE);
        } catch (Exception e) {
            EventLog.add(getString(R.string.log_reserve_unavailable, String.valueOf(e.getMessage())));
            Toast.makeText(this, R.string.reserve_no_dialog, Toast.LENGTH_LONG).show();
            askPath();
        }
    }

    private void askPath() {
        EditText input = new EditText(this);
        input.setHint(R.string.path_hint);
        input.setSingleLine(true);
        new AlertDialog.Builder(this)
                .setTitle(R.string.path_title)
                .setMessage(R.string.path_message)
                .setView(input)
                .setPositiveButton(R.string.done, (d, w) -> {
                    String path = PathTarget.fromTypedText(input.getText().toString());
                    if (path == null) {
                        Toast.makeText(this, R.string.path_bad, Toast.LENGTH_LONG).show();
                        return;
                    }
                    applyPathTarget(path);
                })
                .setNegativeButton(R.string.cancel, null)
                .show();
    }

    private void onReserveFileSaved(Uri saved) {
        String path = PathTarget.fromSavedFile(getContentResolver(), saved);
        removePlaceholder(saved);
        if (path == null) {
            EventLog.add(getString(R.string.log_reserve_unknown, String.valueOf(saved)));
            Toast.makeText(this, R.string.reserve_unknown_folder, Toast.LENGTH_LONG).show();
            askPath();
            return;
        }
        applyPathTarget(path);
    }

    private void removePlaceholder(Uri saved) {
        try {
            if (!DocumentsContract.deleteDocument(getContentResolver(), saved)) getContentResolver().delete(saved, null, null);
        } catch (Exception e) {
            try {
                getContentResolver().delete(saved, null, null);
            } catch (Exception ignored) {
                EventLog.add(getString(R.string.log_reserve_delete_manually));
            }
        }
    }

    private void applyPathTarget(String path) {
        String oldTree = store.targetTree();
        if (oldTree != null) releaseGrant(Uri.parse(oldTree));
        store.setTargetPath(path);
        EventLog.add(getString(R.string.folder_picked, PathTarget.describe(this, path)));
        requestRuntimePermissions();
        if (PathTarget.needsAllFilesAccess()) requestAllFilesAccess();
        renderFolder();
    }

    /** Opens the "All files access" settings; returns false when the device has no such screen. */
    private boolean requestAllFilesAccess() {
        Toast.makeText(this, R.string.allfiles_toast, Toast.LENGTH_LONG).show();
        try {
            startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:" + getPackageName())));
            return true;
        } catch (Exception e) {
            try {
                startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
                return true;
            } catch (Exception ignored) {
                EventLog.add(getString(R.string.log_allfiles_unavailable, String.valueOf(e.getMessage())));
                return false;
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQUEST_RESERVE_FILE) {
            if (resultCode == RESULT_OK && data != null && data.getData() != null) {
                onReserveFileSaved(data.getData());
            } else {
                EventLog.add(getString(R.string.log_reserve_cancelled));
            }
            return;
        }
        if (requestCode != REQUEST_FOLDER) return;
        if (resultCode != RESULT_OK || data == null || data.getData() == null) {
            EventLog.add(getString(R.string.log_folder_cancelled));
            return;
        }
        Uri tree = data.getData();
        try {
            getContentResolver().takePersistableUriPermission(tree,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            if (!TreeWriter.canCreate(getContentResolver(), tree)) {
                throw new IllegalStateException(getString(R.string.folder_read_only));
            }
        } catch (Exception e) {
            EventLog.add(getString(R.string.log_folder_rejected, String.valueOf(e.getMessage())));
            Toast.makeText(this, getString(R.string.folder_bad_toast, String.valueOf(e.getMessage())), Toast.LENGTH_LONG).show();
            return;
        }
        String old = store.targetTree();
        if (old != null && !old.equals(tree.toString())) releaseGrant(Uri.parse(old));
        store.setTargetTree(tree.toString());
        EventLog.add(getString(R.string.folder_picked, TreeWriter.describe(this, tree)));
        renderFolder();
    }

    private void releaseGrant(Uri tree) {
        try {
            getContentResolver().releasePersistableUriPermission(tree,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        } catch (Exception ignored) {
            // The grant may already be gone.
        }
    }

    private void renderFolder() {
        String tree = store.targetTree();
        String path = store.targetPath();
        if (tree == null && path != null) {
            String text = getString(R.string.folder_custom, PathTarget.describe(this, path));
            targetFolder.setText(PathTarget.needsAllFilesAccess()
                    ? text + "\n" + getString(R.string.folder_needs_allfiles) : text);
            return;
        }
        if (tree == null) {
            targetFolder.setText(R.string.folder_default);
            return;
        }
        Uri uri = Uri.parse(tree);
        boolean granted = false;
        for (UriPermission permission : getContentResolver().getPersistedUriPermissions()) {
            if (permission.getUri().equals(uri) && permission.isWritePermission()) granted = true;
        }
        String text = getString(R.string.folder_custom, TreeWriter.describe(this, uri));
        targetFolder.setText(granted ? text : text + "\n" + getString(R.string.folder_no_access));
    }

    private void renderLog() {
        String text = EventLog.tail();
        if (text.equals(shownLog)) return;
        boolean atBottom = logScroll.getScrollY() + logScroll.getHeight() + 40 >= logView.getHeight();
        boolean first = shownLog.isEmpty();
        shownLog = text;
        logView.setText(colorize(text));
        if (first || atBottom) logScroll.post(() -> logScroll.fullScroll(View.FOCUS_DOWN));
    }

    private static final String[] ERROR_MARKERS = {
            "ошибк", "http 4", "http 5", "подробности ответа", "сервер ответил", "не удалось",
            "не подошла", "недоступн", "не подходят", "не совпал", "не закрываю",
            "error", "response details", "server answered", "could not", "not suitable",
            "unavailable", "no longer valid", "does not match", "not closing", "was rejected"};
    private static final String[] WARNING_MARKERS = {
            "повтор", "ждём wi-fi", "лимитн", "приостановлен", "отменён", "отменено", "отклонил",
            "нужно разрешить", "можно удалить вручную",
            "retry", "waiting for wi-fi", "metered", "paused", "cancelled", "rejected the piece",
            "allow \"all files", "can be deleted manually"};
    private static final String[] SUCCESS_MARKERS = {
            "файл скачан", "сохранён:", "ответ 200", "перекачан", "папка выбрана",
            "file downloaded", "saved:", "response 200", "downloaded, the server", "folder chosen"};

    /** White by default, red for errors, yellow for retries and waiting, green for success. */
    private CharSequence colorize(String text) {
        SpannableStringBuilder out = new SpannableStringBuilder();
        int start = 0;
        while (start < text.length()) {
            int lineEnd = text.indexOf('\n', start);
            boolean hasBreak = lineEnd >= 0;
            if (!hasBreak) lineEnd = text.length();
            String line = text.substring(start, lineEnd);
            int from = out.length();
            out.append(line);
            int color = colorFor(line.toLowerCase(java.util.Locale.ROOT));
            if (color != 0) {
                out.setSpan(new ForegroundColorSpan(color), from, out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
            if (hasBreak) out.append('\n');
            start = hasBreak ? lineEnd + 1 : lineEnd;
        }
        return out;
    }

    private int colorFor(String lowerCaseLine) {
        if (containsAny(lowerCaseLine, ERROR_MARKERS)) return getColor(R.color.log_error);
        if (containsAny(lowerCaseLine, WARNING_MARKERS)) return getColor(R.color.log_warning);
        if (containsAny(lowerCaseLine, SUCCESS_MARKERS)) return getColor(R.color.log_success);
        return 0;
    }

    private static boolean containsAny(String line, String[] markers) {
        for (String marker : markers) {
            if (line.contains(marker)) return true;
        }
        return false;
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
            renderFolder();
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
        status.setText(text.isEmpty() ? getString(R.string.status_first_check) : text);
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
        boolean legacyWrite = Build.VERSION.SDK_INT < 29 || (Build.VERSION.SDK_INT < 30 && store.targetPath() != null);
        if (legacyWrite
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
        }
        if (!needed.isEmpty()) requestPermissions(needed.toArray(new String[0]), 1);
    }
}
