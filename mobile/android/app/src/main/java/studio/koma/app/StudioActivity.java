package studio.koma.app;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.CookieManager;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebChromeClient;
import android.webkit.ValueCallback;
import android.net.Uri;
import android.content.Intent;
import android.widget.LinearLayout;
import android.widget.Button;

/** First-party workspace WebView: ordinary SameSite cookies work without weakening server policy. */
public class StudioActivity extends Activity {
    private WebView view;
    private ValueCallback<Uri[]> upload;
    @Override public void onCreate(Bundle state){
        super.onCreate(state);
        LinearLayout layout=new LinearLayout(this);layout.setOrientation(LinearLayout.VERTICAL);
        Button back=new Button(this);back.setText("返回服务器列表 / 分享与通知");back.setOnClickListener(v->finish());layout.addView(back);
        view=new WebView(this);layout.addView(view,new LinearLayout.LayoutParams(-1,0,1));setContentView(layout);
        view.getSettings().setJavaScriptEnabled(true);view.getSettings().setDomStorageEnabled(true);
        view.getSettings().setAllowFileAccess(false);view.getSettings().setAllowContentAccess(false);
        CookieManager.getInstance().setAcceptCookie(true);
        view.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView web,String url){
                try {KomaMobilePlugin.safeUrl(url.split("[?#]",2)[0]);return false;}catch(Exception error){return true;}
            }
        });
        view.setWebChromeClient(new WebChromeClient(){
            @Override public boolean onShowFileChooser(WebView web,ValueCallback<Uri[]> callback,FileChooserParams params){
                if(upload!=null)upload.onReceiveValue(null);upload=callback;
                try{startActivityForResult(params.createIntent(),42);return true;}catch(Exception error){upload=null;return false;}
            }
        });
        try{view.loadUrl(KomaMobilePlugin.safeUrl(getIntent().getStringExtra("url")));}catch(Exception error){finish();}
    }
    @Override protected void onActivityResult(int request,int result,Intent data){
        super.onActivityResult(request,result,data);
        if(request==42&&upload!=null){upload.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result,data));upload=null;}
    }
    @Override public void onBackPressed(){if(view.canGoBack())view.goBack();else super.onBackPressed();}
    @Override protected void onPause(){CookieManager.getInstance().flush();super.onPause();}
    @Override protected void onDestroy(){if(upload!=null)upload.onReceiveValue(null);view.destroy();super.onDestroy();}
}
