package local.guanchao;

import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.Settings;
import androidx.core.content.FileProvider;
import java.io.File;
import java.io.IOException;
import java.util.Arrays;
import org.json.JSONObject;

final class Updates {
    private Updates() {}

    static void open(Main activity, JSONObject info) throws Exception {
        String name = info.getString("file");
        if (!name.matches("Guanchao-[0-9]+[.][0-9]+([.][0-9]+)?-Android[.]apk"))
            throw new IOException();
        File file = new File(activity.getFilesDir(), "local/updates/" + name);
        PackageManager pm = activity.getPackageManager();
        PackageInfo old = pm.getPackageInfo(activity.getPackageName(), PackageManager.GET_SIGNING_CERTIFICATES);
        PackageInfo next = pm.getPackageArchiveInfo(file.getAbsolutePath(), PackageManager.GET_SIGNING_CERTIFICATES);
        if (next == null || !old.packageName.equals(next.packageName)
            || !info.getString("version").equals(next.versionName)
            || next.getLongVersionCode() <= old.getLongVersionCode()
            || next.signingInfo == null || old.signingInfo == null
            || !Arrays.equals(old.signingInfo.getApkContentsSigners(), next.signingInfo.getApkContentsSigners()))
            throw new IOException();
        Uri uri = FileProvider.getUriForFile(activity, "local.guanchao.updates", file);
        activity.runOnUiThread(() -> {
            try {
                if (!pm.canRequestPackageInstalls()) {
                    activity.toast("请允许观潮安装更新，返回后再次点安装");
                    activity.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + old.packageName)));
                    return;
                }
                activity.startActivity(new Intent(Intent.ACTION_VIEW)
                    .setDataAndType(uri, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
            } catch (RuntimeException e) { activity.toast("系统未允许安装更新"); }
        });
    }
}
