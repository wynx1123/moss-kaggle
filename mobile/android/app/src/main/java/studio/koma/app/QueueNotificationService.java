package studio.koma.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONObject;

public class QueueNotificationService extends Service {
    private ScheduledExecutorService worker;
    private String url,cookie;
    private long started;
    private Notification notification(String message) {
        Intent stop=new Intent(this,QueueNotificationService.class).setAction("stop");
        PendingIntent pending=PendingIntent.getService(this,1,stop,PendingIntent.FLAG_UPDATE_CURRENT|PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder=Build.VERSION.SDK_INT>=26?new Notification.Builder(this,"koma-queue"):new Notification.Builder(this);
        return builder.setContentTitle("Koma Studio 队列").setContentText(message).setSmallIcon(android.R.drawable.ic_menu_gallery)
                .setOngoing(true).addAction(android.R.drawable.ic_media_pause,"停止通知",pending).build();
    }
    @Override public int onStartCommand(Intent intent,int flags,int id) {
        if(intent==null||"stop".equals(intent.getAction())){stopSelf();return START_NOT_STICKY;}
        if(Build.VERSION.SDK_INT>=26)((NotificationManager)getSystemService(NOTIFICATION_SERVICE)).createNotificationChannel(new NotificationChannel("koma-queue","队列进度",NotificationManager.IMPORTANCE_LOW));
        startForeground(808,notification("正在读取队列"));url=intent.getStringExtra("url");cookie=intent.getStringExtra("cookie");started=System.currentTimeMillis();
        if(worker!=null)worker.shutdownNow();worker=Executors.newSingleThreadScheduledExecutor();worker.scheduleWithFixedDelay(this::poll,0,15,TimeUnit.SECONDS);
        return START_NOT_STICKY;
    }
    private void poll() {
        if(System.currentTimeMillis()-started>5L*60*60*1000){stopSelf();return;}
        HttpURLConnection connection=null;
        try {
            connection=(HttpURLConnection)new URL(KomaMobilePlugin.safeUrl(url)+"/api/queue").openConnection();connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(10000);connection.setReadTimeout(10000);connection.setRequestProperty("Cookie",cookie);
            if(connection.getResponseCode()==401||connection.getResponseCode()==403){stopSelf();return;}
            if(connection.getResponseCode()!=200)return;
            JSONObject response=new JSONObject(new String(KomaMobilePlugin.boundedRead(connection.getInputStream()),StandardCharsets.UTF_8));
            JSONArray jobs=response.optJSONArray("items");if(jobs==null)jobs=response.optJSONArray("jobs");if(jobs==null)return;
            int queued=0,running=0,done=0;
            for(int i=0;i<jobs.length();i++){String state=jobs.getJSONObject(i).optString("status");if("queued".equals(state))queued++;if("running".equals(state))running++;if("done".equals(state))done++;}
            ((NotificationManager)getSystemService(NOTIFICATION_SERVICE)).notify(808,notification("运行 "+running+" · 等待 "+queued+" · 完成 "+done));
        }catch(Exception ignored){}finally{if(connection!=null)connection.disconnect();}
    }
    @Override public void onDestroy(){if(worker!=null)worker.shutdownNow();super.onDestroy();}
    @Override public IBinder onBind(Intent intent){return null;}
}
