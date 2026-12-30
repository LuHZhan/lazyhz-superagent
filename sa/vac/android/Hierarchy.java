package sa.vac;

import com.android.uiautomator.core.Configurator;
import com.android.uiautomator.testrunner.UiAutomatorTestCase;

/** Read one UI hierarchy without waiting for the entire animated window to become idle. */
@SuppressWarnings("deprecation")
public final class Hierarchy extends UiAutomatorTestCase {
    public void testSnapshot() throws Exception {
        Configurator.getInstance().setWaitForIdleTimeout(0);
        String name = getParams().getString("snapshot");
        if (name == null || !name.matches("sa-vac-[a-f0-9]{32}\\.xml")) {
            throw new IllegalArgumentException("Invalid snapshot name");
        }
        java.io.File dir = new java.io.File("/data/local/tmp");
        java.io.File actual = new java.io.File(android.os.Environment.getDataDirectory(), "local/tmp");
        java.io.File file = new java.io.File(actual, name);
        java.io.File dest = new java.io.File(dir, name);
        assertTrue(actual.getCanonicalFile().equals(dir) ||
            actual.getCanonicalFile().equals(new java.io.File(dir, "local/tmp")));
        boolean parent = actual.getParentFile().mkdir();
        boolean created = actual.mkdir();
        try {
            for (int i = 0; i < 3 && file.length() == 0; ++i) {
                Thread.sleep(250);
                getUiDevice().dumpWindowHierarchy(name);
            }
            assertTrue("No active window", file.length() > 0);
            if (!file.equals(dest)) assertTrue(file.renameTo(dest));
        } finally {
            if (created) actual.delete();
            if (parent) actual.getParentFile().delete();
        }
    }
}
