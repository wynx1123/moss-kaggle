package studio.koma.app;

import android.Manifest;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.webkit.CookieManager;
import androidx.core.content.ContextCompat;
import android.content.pm.PackageManager;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;
import java.io.InputStream;
import java.io.ByteArrayOutputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

@CapacitorPlugin(name="KomaMobile", permissions={@Permission(alias="notifications", strings={Manifest.permission.POST_NOTIFICATIONS})})
public class KomaMobilePlugin extends Plugin {
    static byte[] boundedRead(InputStream input) throws Exception {
        try(InputStream source=input;ByteArrayOutputStream out=new ByteArrayOutputStream()){
            byte[] buffer=new byte[16384];int count;
            while((count=source.read(buffer))!=-1){if(out.size()+count>2*1024*1024)throw new Exception("响应过大");out.write(buffer,0,count);}
            return out.toByteArray();
        }
    }
    @PluginMethod public void open(PluginCall call) {
        try {
            String selected=safeUrl(prefs().getString("selected",""));
            getActivity().runOnUiThread(()->getActivity().startActivity(new Intent(getContext(),StudioActivity.class).putExtra("url",selected)));
            call.resolve();
        }catch(Exception error){call.reject("请先添加服务器");}
    }
    static Intent sharedIntent;
    private SharedPreferences prefs() { return getContext().getSharedPreferences("koma-servers",0); }
    static String safeUrl(String value) throws Exception {
        Uri uri=Uri.parse(value.trim());
        if (!"https".equals(uri.getScheme()) || uri.getHost()==null || uri.getUserInfo()!=null || uri.getQuery()!=null || uri.getFragment()!=null)
            throw new Exception("请输入无账号密码的 HTTPS 工作台地址");
        return value.trim().replaceAll("/+$", "");
    }
    private JSONArray items() throws Exception { return new JSONArray(prefs().getString("items","[]")); }
    @PluginMethod public void servers(PluginCall call) {
        try { JSObject result=new JSObject();result.put("items",new JSArray(items().toString()));result.put("selected",prefs().getString("selected",""));call.resolve(result); }
        catch(Exception error){ call.reject("无法读取服务器列表"); }
    }
    @PluginMethod public void add(PluginCall call) {
        try {
            String url=safeUrl(call.getString("url","")), name=call.getString("name","Koma Studio");
            JSONArray list=items();
            for(int i=0;i<list.length();i++)if(url.equals(list.getJSONObject(i).getString("url"))){call.resolve();return;}
            if(list.length()>=20)throw new Exception("最多保存 20 个服务器");
            JSONObject entry=new JSONObject();entry.put("url",url);entry.put("name",name.substring(0,Math.min(name.length(),80)));list.put(entry);
            prefs().edit().putString("items",list.toString()).putString("selected",url).apply();call.resolve();
        }catch(Exception error){call.reject(error.getMessage());}
    }
    @PluginMethod public void select(PluginCall call) {
        try {
            String url=safeUrl(call.getString("url",""));JSONArray list=items();boolean found=false;
            for(int i=0;i<list.length();i++)if(url.equals(list.getJSONObject(i).getString("url")))found=true;
            if(!found)throw new Exception("请先添加服务器");
            prefs().edit().putString("selected",url).apply();call.resolve();
        }catch(Exception error){call.reject(error.getMessage());}
    }
    @PluginMethod public void remove(PluginCall call) {
        try {
            String url=call.getString("url","");JSONArray before=items(),after=new JSONArray();
            for(int i=0;i<before.length();i++)if(!url.equals(before.getJSONObject(i).getString("url")))after.put(before.get(i));
            prefs().edit().putString("items",after.toString()).putString("selected",after.length()>0?after.getJSONObject(0).getString("url"):"").apply();call.resolve();
        }catch(Exception error){call.reject("无法移除服务器");}
    }
    @Override protected void handleOnNewIntent(Intent intent) {
        super.handleOnNewIntent(intent);sharedIntent=intent;
        if(Intent.ACTION_SEND.equals(intent.getAction()))notifyListeners("sharedImage",new JSObject(),true);
    }
    @PluginMethod public void importShared(PluginCall call) {
        String selected=prefs().getString("selected","");
        String cookie=CookieManager.getInstance().getCookie(selected);
        Intent intent=sharedIntent;
        if(selected.isEmpty()||cookie==null){call.reject("请先选择服务器并登录");return;}
        if(intent==null||!Intent.ACTION_SEND.equals(intent.getAction())){call.reject("尚未收到系统分享图片");return;}
        Uri uri=intent.getParcelableExtra(Intent.EXTRA_STREAM);
        String mime=uri==null?null:getContext().getContentResolver().getType(uri);
        if(uri==null||!("image/png".equals(mime)||"image/jpeg".equals(mime)||"image/webp".equals(mime))){call.reject("分享仅支持 PNG / JPEG / WebP 图片");return;}
        getBridge().execute(()->{
            HttpURLConnection connection=null;
            try {
                URL url=new URL(safeUrl(selected)+"/api/gallery/import");
                connection=(HttpURLConnection)url.openConnection();connection.setInstanceFollowRedirects(false);
                connection.setRequestMethod("POST");connection.setConnectTimeout(15000);connection.setReadTimeout(60000);connection.setDoOutput(true);
                connection.setRequestProperty("Cookie",cookie);connection.setRequestProperty("Origin",url.getProtocol()+"://"+url.getAuthority());
                String boundary="KomaAndroidBoundary"+System.nanoTime();
                connection.setRequestProperty("Content-Type","multipart/form-data; boundary="+boundary);connection.setChunkedStreamingMode(65536);
                try(OutputStream output=connection.getOutputStream();InputStream input=getContext().getContentResolver().openInputStream(uri)){
                    output.write(("--"+boundary+"\r\nContent-Disposition: form-data; name=\"file\"; filename=\"shared.png\"\r\nContent-Type: "+mime+"\r\n\r\n").getBytes(StandardCharsets.UTF_8));
                    byte[] buffer=new byte[65536];int count;long total=0;
                    while((count=input.read(buffer))!=-1){total+=count;if(total>32L*1024*1024)throw new Exception("图片超过 32 MiB");output.write(buffer,0,count);}
                    output.write(("\r\n--"+boundary+"--\r\n").getBytes(StandardCharsets.UTF_8));
                }
                if(connection.getResponseCode()!=200)throw new Exception("导入失败，请重新登录并确认服务器支持图片格式");
                byte[] data=boundedRead(connection.getInputStream());
                JSONObject response=new JSONObject(new String(data,StandardCharsets.UTF_8));
                JSONObject entry=response.optJSONObject("item");
                if(entry==null)entry=response.getJSONArray("items").getJSONObject(0);
                JSObject result=new JSObject();result.put("name",entry.getString("name"));sharedIntent=null;call.resolve(result);
            }catch(Exception error){call.reject("图片分享导入未完成，请检查登录和网络");}
            finally{if(connection!=null)connection.disconnect();}
        });
    }
    @PluginMethod public void queueNotifications(PluginCall call) {
        if(Build.VERSION.SDK_INT>=33&&getPermissionState("notifications")!=com.getcapacitor.PermissionState.GRANTED){requestPermissionForAlias("notifications",call,"notificationPermission");return;}
        startNotifications(call);
    }
    @PermissionCallback private void notificationPermission(PluginCall call) {
        if(getPermissionState("notifications")!=com.getcapacitor.PermissionState.GRANTED){call.reject("需要通知权限显示队列进度");return;}
        startNotifications(call);
    }
    private void startNotifications(PluginCall call) {
        String selected=prefs().getString("selected","");String cookie=CookieManager.getInstance().getCookie(selected);
        if(selected.isEmpty()||cookie==null){call.reject("请先选择服务器并登录");return;}
        Intent intent=new Intent(getContext(),QueueNotificationService.class);intent.putExtra("url",selected);intent.putExtra("cookie",cookie);
        ContextCompat.startForegroundService(getContext(),intent);call.resolve();
    }
}
