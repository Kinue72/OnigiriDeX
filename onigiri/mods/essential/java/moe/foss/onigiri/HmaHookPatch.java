package moe.foss.onigiri;

import java.io.IOException;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.zip.Adler32;

/**
 * Adapter 4: prepare oss-177's original-call trampoline before publishing its hook (adapter 2),
 * and drop the forced GC from its boot-time preset scan (adapter 3).
 */
final class HmaHookPatch {
    private static byte[] hex(String text) {
        byte[] bytes = new byte[text.length() / 2];
        for (int i = 0; i < bytes.length; i++) bytes[i] = (byte) Integer.parseInt(text.substring(i * 2, i * 2 + 2), 16);
        return bytes;
    }

    static byte[] apply(byte[] original) throws Exception {
        // These offsets and registers belong only to the reviewed upstream dex, never a guessed version.
        MessageDigest sha256 = MessageDigest.getInstance("SHA-256");
        if (!Arrays.equals(sha256.digest(original), hex("099fcd78990236fe6c92945f38582778b39d65a31f9b14f820a77f4aad292851"))) {
            throw new IOException("Unsupported HMA hook engine; ROM update required");
        }
        byte[] dex = original.clone();
        // Hooks.hookSwap: invoker -> original first, then target -> invoker. Save the first result in v2/v3.
        byte[] calls = hex("71404910b4dc0b02714049104b100b00");
        System.arraycopy(calls, 0, dex, 0x4d60a, calls.length);
        dex[0x4d60a + 32] = 0x32; // Pair.second boxes v2/v3 instead of p0/p1.
        // AppPresets.readManifest runs System.gc() and drops its manifest cache whenever
        // freeMemory() < 2 MB, which its own allocation churn keeps setting off. On a busy boot the
        // repeated blocking GCs can keep the scan running past the loader's deadline. 0 never matches.
        Arrays.fill(dex, 0x91668, 0x9166c, (byte) 0); // const-wide/32 v4, 0x1f4000
        MessageDigest sha1 = MessageDigest.getInstance("SHA-1");
        sha1.update(dex, 32, dex.length - 32);
        System.arraycopy(sha1.digest(), 0, dex, 12, 20);
        Adler32 checksum = new Adler32();
        checksum.update(dex, 12, dex.length - 12);
        long value = checksum.getValue();
        for (int i = 0; i < 4; i++) dex[8 + i] = (byte) (value >>> (i * 8));
        if (!Arrays.equals(sha256.digest(dex), hex("8ec5c9c8489ee7adc97bc0de9e91086f8215e63c615d495fef94147ecea9d791"))) {
            throw new IOException("HMA hook patch verification failed");
        }
        return dex;
    }
}
