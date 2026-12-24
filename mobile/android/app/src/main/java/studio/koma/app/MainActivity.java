package studio.koma.app;

import com.getcapacitor.BridgeActivity;
import android.os.Bundle;

public class MainActivity extends BridgeActivity {
    @Override public void onCreate(Bundle state) {
        registerPlugin(KomaMobilePlugin.class);
        super.onCreate(state);
        KomaMobilePlugin.sharedIntent = getIntent();
    }
}
