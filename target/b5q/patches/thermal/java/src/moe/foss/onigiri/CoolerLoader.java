package moe.foss.onigiri;

import android.content.Context;
import android.os.SystemProperties;
import android.util.Log;
import java.io.InputStream;
import java.util.List;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;

public final class CoolerLoader {
    public static Document load(Context context, Document stock, List<Document> base, String prop, String asset) {
        if (!SystemProperties.getBoolean(prop, false)) return null;
        try (InputStream in = context.getAssets().open(asset)) {
            Document changes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(in);
            return CoolerPolicy.apply(stock, base.get(0), changes);
        } catch (Exception e) {
            Log.w("OnigiriOverclocking", "Using stock Flip5 policy", e);
            return null;
        }
    }
}
