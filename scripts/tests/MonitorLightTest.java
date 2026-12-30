package moe.foss.onigiri;

import java.util.Arrays;
import java.util.function.DoubleUnaryOperator;

public class MonitorLightTest {
    /** Plays a light (seconds to lux) at the service's 250 ms and returns how often Auto moves. */
    private static int moves(double seconds, double from, DoubleUnaryOperator light) {
        MonitorLight smooth = new MonitorLight();
        double held = smooth.update(0, from, -1);
        int moves = 0;
        for (long now = 250; now <= seconds * 1000; now += 250) {
            double next = smooth.update(now, light.applyAsDouble(now / 1000.0), held);
            moves += next == held ? 0 : 1;
            held = next;
        }
        last = held;
        return moves;
    }

    private static double last;

    public static void main(String[] args) {
        assert moves(60, 5, t -> t % 3 < 1 ? 40 : 4) == 0 : "street lights";
        assert moves(60, 3000, t -> t % 4 < 1.5 ? 600 : 3000) <= 1 : "trees";
        assert moves(20, 3000, t -> t < 3 ? 30 : 3000) == 0 : "a bridge";
        assert moves(60, 1, t -> t % 2 < 1 ? 0 : 2) == 0 : "a lux or two in the dark";
        assert moves(30, 3000, t -> 10) == 1 && last < 15 : "a tunnel";
        assert moves(8, 10, t -> 3000) == 1 && last > 1500 : "out of the tunnel";
        int dusk = moves(1800, 3000, t -> 3000 * Math.exp(-t / 260));
        assert dusk >= 3 && dusk <= 6 : "dusk moved " + dusk + " times";

        // The sensor only reports changes: a reading after a quiet minute is still one reading.
        MonitorLight quiet = new MonitorLight();
        double held = quiet.update(0, 10, -1);
        assert quiet.settled();
        assert quiet.update(60000, 5000, held) == held && !quiet.settled();

        int[] curve = {10, 32, 55, 77, 100};
        assert Arrays.equals(MonitorLight.learn(curve, 0.25, 55), new int[] {25, 55, 70, 85, 100});
        for (int step = 0; step <= 20; step++) {
            for (int level = 0; level <= 100; level += 5) {
                int[] learned = MonitorLight.learn(curve, step / 20.0, level);
                double got = MonitorLight.at(learned, step / 20.0);
                assert Math.abs(got - level) <= 1.5 : step + " " + level + " " + Arrays.toString(learned);
                for (int i = 1; i < learned.length; i++) {
                    assert learned[i] >= learned[i - 1] : Arrays.toString(learned);
                }
            }
        }
        // A level for the night and one for the day are both kept.
        for (int i = 0; i < 6; i++) {
            curve = MonitorLight.learn(MonitorLight.learn(curve, 0.1, 20), 0.6, 90);
        }
        assert Math.abs(MonitorLight.at(curve, 0.1) - 20) < 4 : Arrays.toString(curve);
    }
}
