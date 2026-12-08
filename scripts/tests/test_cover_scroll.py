#!/usr/bin/env python3
"""Tests OnigiriCoverScrollPolicy (compiled with javac) and the cover-scroll patch contract."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COVERSCROLL_DIR = ROOT / "target/b5q/patches/cover_display/java/coverscroll"
POLICY_JAVA = COVERSCROLL_DIR / "src/android/widget/OnigiriCoverScrollPolicy.java"
SCROLL_JAVA = COVERSCROLL_DIR / "src/android/widget/OnigiriCoverScroll.java"
CUSTOMIZE_SH = ROOT / "target/b5q/patches/cover_display/customize.sh"
PATCH_FILE = (
    ROOT
    / "target/b5q/patches/cover_display/smali/system/framework/framework.jar"
    / "0007-Scroll-overflowing-content-on-the-cover.patch"
)

HARNESS_JAVA = r"""
package android.widget;

public final class OnigiriCoverScrollPolicyTest {
    private static void check(boolean cond, String msg) {
        if (!cond) {
            throw new AssertionError(msg);
        }
    }

    public static void main(String[] args) {
        // Cover display geometries: natural (352x339), portrait (339x352), cutout-masked (308x352)
        check(OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, false, 352, 339), "cover landscape");
        check(OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, false, 339, 352), "cover portrait");
        check(OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, false, 308, 352), "cover masked");

        // Must never trigger on inner panel, DeX, external displays, or mirror fits
        check(!OnigiriCoverScrollPolicy.isCoverGeometry(0, 0, false, 360, 880), "inner panel");
        check(!OnigiriCoverScrollPolicy.isCoverGeometry(2, 5, false, 352, 339), "non-primary display");
        check(!OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, true, 352, 339), "desktop mode");
        check(!OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, false, 602, 339), "mirror fit wide");
        check(!OnigiriCoverScrollPolicy.isCoverGeometry(0, 5, false, 0, 339), "zero width");

        // Disqualified scrollable / foreign-toolkit widget class names
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("androidx.core.widget.NestedScrollView"), "NestedScrollView");
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("androidx.recyclerview.widget.RecyclerView"), "RecyclerView");
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("androidx.viewpager2.widget.ViewPager2"), "ViewPager2");
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("androidx.compose.ui.platform.ComposeView"), "ComposeView");
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("io.flutter.embedding.android.FlutterView"), "FlutterView");
        check(OnigiriCoverScrollPolicy.isDisqualifiedClassName("com.sec.android.app.launcher.PagedView"), "PagedView");
        check(!OnigiriCoverScrollPolicy.isDisqualifiedClassName("com.VCB.ui.views.OTPNumberView"), "OTPNumberView allowed");
        check(!OnigiriCoverScrollPolicy.isDisqualifiedClassName("android.widget.LinearLayout"), "LinearLayout allowed");
        check(!OnigiriCoverScrollPolicy.isDisqualifiedClassName(null), "null safe");

        // Scroll clamping
        check(OnigiriCoverScrollPolicy.clampScroll(-50, 300) == 0, "clamp negative");
        check(OnigiriCoverScrollPolicy.clampScroll(150, 300) == 150, "clamp mid");
        check(OnigiriCoverScrollPolicy.clampScroll(500, 300) == 300, "clamp over max");
        check(OnigiriCoverScrollPolicy.clampScroll(50, 0) == 0, "clamp zero max");

        // Navigation bar overlap (edge-to-edge vs already inset)
        check(OnigiriCoverScrollPolicy.computeOverlap(0, 748, 748, 32) == 32, "edge-to-edge gesture bar");
        check(OnigiriCoverScrollPolicy.computeOverlap(0, 748, 748, 96) == 96, "edge-to-edge 3-button bar");
        check(OnigiriCoverScrollPolicy.computeOverlap(94, 622, 748, 32) == 0, "already inset above nav bar");
        check(OnigiriCoverScrollPolicy.computeOverlap(0, 700, 748, 96) == 48, "partial overlap");
        check(OnigiriCoverScrollPolicy.computeOverlap(0, 748, 748, 0) == 0, "no nav bar");

        // Child focus scroll delta
        check(OnigiriCoverScrollPolicy.computeScrollDelta(500, 620, 0, 500, 400) == 120, "scroll down to focused field");
        check(OnigiriCoverScrollPolicy.computeScrollDelta(50, 150, 200, 500, 400) == -150, "scroll up to focused field");
        check(OnigiriCoverScrollPolicy.computeScrollDelta(100, 200, 0, 500, 400) == 0, "already visible");
        check(OnigiriCoverScrollPolicy.computeScrollDelta(800, 950, 0, 500, 300) == 300, "capped by maxScroll");
    }
}
"""


class CoverScrollTest(unittest.TestCase):
    def test_policy_java_behavior(self):
        with tempfile.TemporaryDirectory(prefix="cover-scroll-test-") as tmp:
            tmp_path = Path(tmp)
            harness = tmp_path / "OnigiriCoverScrollPolicyTest.java"
            harness.write_text(HARNESS_JAVA, encoding="utf-8")
            subprocess.run(
                ["javac", "--release", "8", "-Xlint:-options", "-d", tmp, str(POLICY_JAVA), str(harness)],
                check=True,
            )
            subprocess.run(
                ["java", "-ea", "-cp", tmp, "android.widget.OnigiriCoverScrollPolicyTest"],
                check=True,
            )

    def test_patch_and_build_wiring_contract(self):
        customize = CUSTOMIZE_SH.read_text(encoding="utf-8")
        self.assertIn(
            'BUILD_JAVA "system" "system/framework/framework.jar" "smali_classes6" "$MODPATH/java/coverscroll"',
            customize,
        )
        patch = PATCH_FILE.read_text(encoding="utf-8")
        scroll_src = SCROLL_JAVA.read_text(encoding="utf-8")
        called = sorted(set(re.findall(r"Landroid/widget/OnigiriCoverScroll;->([A-Za-z0-9_]+)\(", patch)))
        self.assertTrue(called, "Expected FrameLayout patch to invoke OnigiriCoverScroll")
        for method in called:
            self.assertRegex(
                scroll_src,
                rf"\bpublic\s+(?:static\s+)?[A-Za-z0-9_<>\[\].]+\s+{re.escape(method)}\s*\(",
                f"Smali calls OnigiriCoverScroll.{method}, missing from OnigiriCoverScroll.java",
            )


if __name__ == "__main__":
    unittest.main()
