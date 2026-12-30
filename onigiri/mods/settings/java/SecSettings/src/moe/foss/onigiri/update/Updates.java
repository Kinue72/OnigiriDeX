package moe.foss.onigiri.update;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Typeface;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Environment;
import android.os.SemSystemProperties;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.format.Formatter;
import android.text.style.BulletSpan;
import android.text.style.StyleSpan;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.ZipFile;

/**
 * Software update (Settings > Onigiri Software). Checks read update.json from the latest GitHub
 * release (scripts/ota_manifest.py): the package for this model and build, or a complete one that
 * installs over any older build, and what's new. An install writes what to download to a file and
 * tells onigiri-update.sh through sys.onigiri.update.*; it downloads as root, reports progress the
 * same way and restarts to recovery, after asking when it was a complete build. UpdateJobService
 * checks twice a day and notifies once per release. A package from storage (Install from storage)
 * is copied into Settings' own files and handed over by path instead.
 */
public final class Updates {
    private static final String RELEASES = "https://github.com/Kinue72/OnigiriDeX/releases";
    static final String FRAGMENT = "moe.foss.onigiri.update.UpdateSettingsFragment";
    /** Settings.Global switch for the notification, on by default. */
    static final String NOTIFY = "onigiri_update_notify";
    static final String CHANNEL = "onigiri_update";
    static final int AVAILABLE = 1, UPDATED = 2, READY = 3;
    private static final int JOB = 0x6f6e6901;

    /** What a check found. */
    public static final class Offer {
        /** The latest release and the installed one's tag (null when it isn't a recent release). */
        public String tag, installedTag;
        public boolean upToDate;
        /**
         * What to download to update this build, for onigiri-update.sh: "url size sha256" lines.
         * Null when only Odin can.
         */
        public String files;
        /** Of all files. */
        public long size;
        /** The files are the parts of a complete build. */
        public boolean full;
        /** The release they install: not the latest when that one is a small update to a complete build. */
        public String target;
        /** What's new since the installed build, or in it when it's up to date. */
        public final List<String> news = new ArrayList<String>(), fixes = new ArrayList<String>();
    }

    private Updates() {
    }

    static SharedPreferences prefs(Context c) {
        return c.createDeviceProtectedStorageContext().getSharedPreferences("onigiri_update", 0);
    }

    /** The releases, or sys.onigiri.update.releases instead (testing). */
    static String releases() {
        return SemSystemProperties.get("sys.onigiri.update.releases", RELEASES);
    }

    static String version() {
        return SemSystemProperties.get("ro.onigiri.version", "");
    }

    /** Fetches update.json and keeps it; on the network, so never on the main thread. */
    static Offer check(Context c) throws IOException, JSONException {
        HttpURLConnection http = (HttpURLConnection) new URL(releases() + "/latest/download/update.json").openConnection();
        http.setConnectTimeout(20000);
        http.setReadTimeout(20000);
        try {
            if (http.getResponseCode() != 200) throw new IOException("HTTP " + http.getResponseCode());
            InputStream in = http.getInputStream();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            for (int n; (n = in.read(buffer)) > 0; ) out.write(buffer, 0, n);
            String json = out.toString("UTF-8");
            Offer offer = parse(json);
            prefs(c).edit().putString("json", json).putLong("checked", System.currentTimeMillis()).apply();
            // Installed some other way (Odin): the offer is gone.
            if (offer.upToDate) c.getSystemService(NotificationManager.class).cancel(AVAILABLE);
            return offer;
        } finally {
            http.disconnect();
        }
    }

    /** The last check's result, or null before the first. */
    static Offer cached(Context c) {
        String json = prefs(c).getString("json", null);
        try {
            return json == null ? null : parse(json);
        } catch (JSONException e) {
            return null;
        }
    }

    static Offer parse(String json) throws JSONException {
        JSONObject root = new JSONObject(json);
        String current = version();
        Offer offer = new Offer();
        offer.tag = offer.target = root.getString("tag");
        offer.upToDate = current.equals(root.getString("version"));
        JSONArray releases = root.getJSONArray("releases");
        String name = SemSystemProperties.get("ro.product.vendor.model", "");
        JSONObject model = root.getJSONObject("updates").optJSONObject(name);
        JSONObject pkg = model == null ? null : model.optJSONObject(current);
        JSONObject full = root.optJSONObject("full") == null ? null : root.getJSONObject("full").optJSONObject(name);
        if (offer.upToDate) {
            // Nothing to install.
        } else if (pkg != null) {
            offer.target = pkg.optString("tag", offer.tag);
            addFile(offer, offer.tag, pkg);
        } else if (full != null && olderThan(full, releases)) {
            offer.full = true;
            offer.target = full.getString("tag");
            JSONArray files = full.getJSONArray("files");
            for (int i = 0; i < files.length(); i++) addFile(offer, offer.target, files.getJSONObject(i));
        }
        for (int i = 0; i < releases.length(); i++) {
            JSONObject release = releases.getJSONObject(i);
            if (!offer.upToDate && current.equals(release.getString("version"))) {
                offer.installedTag = release.getString("tag");
                break;
            }
            add(offer.news, release.optJSONArray("new"));
            add(offer.fixes, release.optJSONArray("fixed"));
            if (offer.upToDate) {
                offer.installedTag = offer.tag;
                break;
            }
        }
        return offer;
    }

    private static void addFile(Offer offer, String tag, JSONObject file) throws JSONException {
        long size = file.getLong("size");
        offer.files = (offer.files == null ? "" : offer.files) + releases() + "/download/" + tag + "/"
                + file.getString("file") + " " + size + " " + file.getString("sha256") + "\n";
        offer.size += size;
    }

    /** Whether the installed build is from before a complete one: by the releases, or by its date when none lists it. */
    private static boolean olderThan(JSONObject full, JSONArray releases) throws JSONException {
        boolean passed = false;
        for (int i = 0; i < releases.length(); i++) {
            String version = releases.getJSONObject(i).getString("version");
            if (version.equals(version())) return passed;
            passed |= version.equals(full.getString("version"));
        }
        Matcher built = Pattern.compile("\\d{4}-\\d\\d-\\d\\d").matcher(SemSystemProperties.get("ro.onigiri.build", ""));
        return !version().equals(full.getString("version")) && built.find() && built.group().compareTo(full.getString("date")) < 0;
    }

    private static void add(List<String> list, JSONArray items) throws JSONException {
        for (int i = 0; items != null && i < items.length(); i++) list.add(items.getString(i));
    }

    /** New and Fixed, each a heading over a bulleted list. */
    static CharSequence notes(Context c, Offer offer) {
        SpannableStringBuilder text = new SpannableStringBuilder();
        section(c, text, "onigiri_update_new", offer.news);
        section(c, text, "onigiri_update_fixed", offer.fixes);
        int end = text.length();
        while (end > 0 && text.charAt(end - 1) == '\n') end--;
        return text.subSequence(0, end);
    }

    private static void section(Context c, SpannableStringBuilder text, String heading, List<String> items) {
        if (items.isEmpty()) return;
        if (text.length() > 0) text.append('\n');
        int start = text.length();
        text.append(string(c, heading)).append('\n');
        text.setSpan(new StyleSpan(Typeface.BOLD), start, text.length() - 1, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        int gap = Math.round(8 * c.getResources().getDisplayMetrics().density);
        for (String item : items) {
            start = text.length();
            text.append(item).append('\n');
            text.setSpan(new BulletSpan(gap), start, text.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
    }

    static String size(Context c, long bytes) {
        return Formatter.formatShortFileSize(c, bytes);
    }

    /** One of Settings' strings by name: resource IDs added by patches move between builds. */
    static String string(Context c, String name, Object... args) {
        return c.getString(c.getResources().getIdentifier(name, "string", c.getPackageName()), args);
    }

    // The installer (onigiri-update.sh), through system properties.

    static boolean running() {
        return !SemSystemProperties.get("sys.onigiri.update", "").isEmpty();
    }

    /** downloading, ready (waits for restart()), verifying, restarting, failed, or empty. */
    static String state() {
        return SemSystemProperties.get("sys.onigiri.update.state", "");
    }

    static long progress() {
        try {
            return Long.parseLong(SemSystemProperties.get("sys.onigiri.update.progress", "0")) * 1024;
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    /** What a failure or a restart left of a download; it counts for the next one. */
    static long saved() {
        try {
            return Long.parseLong(SemSystemProperties.get("sys.onigiri.update.saved", "0")) * 1024;
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    /** The release being installed: a check may find a newer one meanwhile. */
    static String target(Context c) {
        return prefs(c).getString("target", "");
    }

    static long total(Context c) {
        return prefs(c).getLong("total", 0);
    }

    static void install(Context c, Offer offer) {
        prefs(c).edit().putString("target", offer.target).putLong("total", offer.size).apply();
        SemSystemProperties.set("sys.onigiri.update.interface", offer.full ? wifi(c) : "");
        start(c, offer.files, "downloading");
    }

    /** The Wi-Fi interface a complete build stays on, so that it doesn't go on over mobile data; "" when not on Wi-Fi. */
    private static String wifi(Context c) {
        ConnectivityManager manager = c.getSystemService(ConnectivityManager.class);
        Network network = manager.getActiveNetwork();
        NetworkCapabilities is = network == null ? null : manager.getNetworkCapabilities(network);
        LinkProperties link = network == null ? null : manager.getLinkProperties(network);
        return is != null && link != null && link.getInterfaceName() != null
                && is.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && !is.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                && is.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) ? link.getInterfaceName() : "";
    }

    /** Installs the package importPackage kept. */
    static void installLocal(Context c, String sha256) {
        File file = localPackage(c);
        start(c, file.getPath() + " " + file.length() + " " + sha256 + "\n", "verifying");
    }

    private static void start(Context c, String files, String state) {
        File list = new File(localPackage(c).getParentFile(), "update.list");
        try {
            FileOutputStream out = new FileOutputStream(list);
            try {
                out.write(files.getBytes("UTF-8"));
            } finally {
                out.close();
            }
        } catch (IOException e) {
            SemSystemProperties.set("sys.onigiri.update.state", "failed");
            return;
        }
        SemSystemProperties.set("sys.onigiri.update.state", state);
        SemSystemProperties.set("sys.onigiri.update.progress", "0");
        c.getSystemService(NotificationManager.class).cancel(READY);
        SemSystemProperties.set("sys.onigiri.update.list", list.getPath());
        SemSystemProperties.set("sys.onigiri.update", "install");
    }

    /** Goes on from the ready state. */
    static void restart(Context c) {
        c.getSystemService(NotificationManager.class).cancel(READY);
        SemSystemProperties.set("sys.onigiri.update.state", "verifying");
        SemSystemProperties.set("sys.onigiri.update.restart", "1");
    }

    /** Joining the parts of a complete build has one of them (under 2 GiB) there twice. */
    static final long JOINING = 9L << 28;

    static long missingSpace(Offer offer) {
        return missingSpace(offer.size - saved() + (offer.full ? JOINING : 256L << 20));
    }

    /** How much of this isn't free, or 0. */
    static long missingSpace(long needed) {
        return Math.max(0, needed - Environment.getDataDirectory().getUsableSpace());
    }

    // Install from storage.

    static File localPackage(Context c) {
        return new File(c.createDeviceProtectedStorageContext().getFilesDir(), "update.zip");
    }

    /**
     * Copies a picked file into Settings' files, where onigiri-update.sh takes it from, and returns
     * its sha256. Not on the main thread. Throws when it isn't an OTA package (no updater); whether
     * a small one fits this build only recovery can tell, and it changes nothing when it doesn't.
     */
    static String importPackage(Context c, Uri uri) throws IOException {
        File file = localPackage(c);
        file.getParentFile().mkdirs();
        MessageDigest digest;
        try {
            digest = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IOException(e);
        }
        try {
            InputStream in = c.getContentResolver().openInputStream(uri);
            if (in == null) throw new IOException("Can't open " + uri);
            try {
                OutputStream out = new FileOutputStream(file);
                try {
                    byte[] buffer = new byte[1 << 16];
                    for (int n; (n = in.read(buffer)) > 0; ) {
                        out.write(buffer, 0, n);
                        digest.update(buffer, 0, n);
                    }
                } finally {
                    out.close();
                }
            } finally {
                in.close();
            }
            ZipFile zip = new ZipFile(file);
            try {
                if (zip.getEntry("META-INF/com/google/android/update-binary") == null
                        || zip.getEntry("META-INF/com/google/android/updater-script") == null) {
                    throw new IOException("Not an OTA package");
                }
            } finally {
                zip.close();
            }
        } catch (IOException e) {
            file.delete();
            throw e;
        }
        StringBuilder hex = new StringBuilder();
        for (byte b : digest.digest()) hex.append(String.format("%02x", b));
        return hex.toString();
    }

    /** Whether the package importPackage kept is a complete build, which installs over any other one. */
    static boolean isFull(Context c) {
        try {
            ZipFile zip = new ZipFile(localPackage(c));
            try {
                return zip.getEntry("system.new.dat.br") != null;
            } finally {
                zip.close();
            }
        } catch (IOException e) {
            return false;
        }
    }

    static String displayName(Context c, Uri uri) {
        Cursor cursor = c.getContentResolver().query(uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null);
        if (cursor == null) return uri.getLastPathSegment();
        try {
            return cursor.moveToFirst() ? cursor.getString(0) : uri.getLastPathSegment();
        } finally {
            cursor.close();
        }
    }

    static void cancel(Context c) {
        c.getSystemService(NotificationManager.class).cancel(READY);
        SemSystemProperties.set("sys.onigiri.update", "cancel");
    }

    // Background checks and notifications.

    static void schedule(Context c) {
        JobScheduler jobs = c.getSystemService(JobScheduler.class);
        if (jobs.getPendingJob(JOB) != null) return;
        jobs.schedule(new JobInfo.Builder(JOB, new ComponentName(c, UpdateJobService.class))
                .setPeriodic(12 * 3600 * 1000L)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build());
    }

    static boolean notifyEnabled(Context c) {
        return Settings.Global.getInt(c.getContentResolver(), NOTIFY, 1) != 0;
    }

    /** Tells about a release once, when the switch is on. */
    static void notifyAvailable(Context c, Offer offer) {
        SharedPreferences prefs = prefs(c);
        // With the installed build: some reach a release in two updates, and the second is news too.
        String key = offer.tag + " " + version();
        if (offer.upToDate || !notifyEnabled(c) || key.equals(prefs.getString("notified", null))) return;
        prefs.edit().putString("notified", key).apply();
        String text = offer.files != null
                ? string(c, "onigiri_update_notif_text", offer.tag, size(c, offer.size))
                : string(c, "onigiri_update_notif_full", offer.tag);
        StringBuilder big = new StringBuilder(text);
        for (String item : offer.news) big.append('\n').append(item);
        if (!offer.fixes.isEmpty()) big.append('\n').append(string(c, "onigiri_update_notif_fixes", offer.fixes.size()));
        post(c, AVAILABLE, string(c, "onigiri_update_notif_title"), text, big);
    }

    /** A complete build is downloaded and waits for the user to restart. */
    static void notifyReady(Context c) {
        String text = string(c, "onigiri_update_ready_text", target(c));
        post(c, READY, string(c, "onigiri_update_ready"), text, text);
    }

    static void notifyFailed(Context c) {
        String text = string(c, "onigiri_update_failed");
        post(c, READY, string(c, "onigiri_update_title"), text, text);
    }

    /** After the restart into a build an update installed. */
    static void notifyUpdated(Context c, String tag) {
        c.getSystemService(NotificationManager.class).cancel(AVAILABLE);
        String text = string(c, "onigiri_update_updated_text");
        post(c, UPDATED, string(c, "onigiri_update_updated_title", tag), text, text);
    }

    private static void post(Context c, int id, String title, String text, CharSequence big) {
        NotificationManager manager = c.getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL, string(c, "onigiri_update_title"),
                NotificationManager.IMPORTANCE_DEFAULT));
        Intent page = new Intent().setClassName(c, "com.android.settings.SubSettings")
                .putExtra(":settings:show_fragment", FRAGMENT)
                .putExtra(":settings:show_fragment_title", string(c, "onigiri_update_title"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
        manager.notify(id, new Notification.Builder(c, CHANNEL)
                .setSmallIcon(c.getResources().getIdentifier("ic_system_update", "drawable", c.getPackageName()))
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(big))
                .setContentIntent(PendingIntent.getActivity(c, id, page,
                        PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT))
                .setAutoCancel(true)
                .build());
    }
}
