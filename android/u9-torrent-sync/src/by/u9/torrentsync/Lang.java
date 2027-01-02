package by.u9.torrentsync;

import android.content.Context;
import android.content.res.Configuration;

import java.util.Locale;

/** In-app language (Russian or English). Until the user picks one, the system language decides. */
final class Lang {
    static final String RU = "ru";
    static final String EN = "en";

    private Lang() {
    }

    /** Returns a context whose resources use the language chosen in the app, or {@code base} when none was chosen. */
    static Context wrap(Context base) {
        String code = base.getSharedPreferences(Store.PREFS, Context.MODE_PRIVATE).getString(Store.KEY_LANGUAGE, null);
        if (code == null) return base;
        Configuration configuration = new Configuration(base.getResources().getConfiguration());
        configuration.setLocale(new Locale(code));
        return base.createConfigurationContext(configuration);
    }

    static String get(Context context, int id, Object... args) {
        return wrap(context).getString(id, args);
    }

    /** The language the user currently sees: {@link #RU} or {@link #EN}. */
    static String active(Context context) {
        Locale locale = wrap(context).getResources().getConfiguration().getLocales().get(0);
        return RU.equals(locale.getLanguage()) ? RU : EN;
    }

    static String bytes(Context context, long bytes) {
        Context localized = wrap(context);
        if (bytes < 1024) return bytes + " " + localized.getString(R.string.unit_b);
        int[] units = {R.string.unit_kb, R.string.unit_mb, R.string.unit_gb, R.string.unit_tb};
        double value = bytes;
        int unit = -1;
        do {
            value /= 1024;
            unit++;
        } while (value >= 1024 && unit < units.length - 1);
        Locale locale = localized.getResources().getConfiguration().getLocales().get(0);
        return String.format(locale, "%.1f %s", value, localized.getString(units[unit]));
    }
}
