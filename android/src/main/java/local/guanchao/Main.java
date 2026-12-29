package local.guanchao;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.*;
import android.graphics.Color;
import android.os.*;
import android.view.*;
import android.webkit.*;

import android.print.PrintManager;
import android.widget.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import org.json.*;

public class Main extends Activity {
 private static final String SITE="https://appassets.androidplatform.net";
 private WebView web;
 private AlertDialog timeoutNotice;
 private byte[] export;
 private ValueCallback<android.net.Uri[]> upload;
 private final ExecutorService calls=Executors.newFixedThreadPool(4);
 @Override protected void onCreate(Bundle b){
    super.onCreate(b);
    Monitor.visible=true;
    Monitor.boot(this);
    web=new WebView(this);
    if(Build.HARDWARE.contains("ranchu")||Build.PRODUCT.contains("sdk"))web.setLayerType(View.LAYER_TYPE_SOFTWARE,null);
    FrameLayout root=new FrameLayout(this);
    root.addView(web);
    root.setOnApplyWindowInsetsListener((v,i)->{
        android.graphics.Insets in=i.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
        root.setPadding(in.left,in.top,in.right,in.bottom);
        return WindowInsets.CONSUMED;
    });
    int light=WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS|WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
    getWindow().getInsetsController().setSystemBarsAppearance(light,light);
    root.setBackgroundColor(Color.WHITE);
    setContentView(root);
    WebSettings settings=web.getSettings();
    settings.setJavaScriptEnabled(true);
    settings.setDomStorageEnabled(true);
    settings.setAllowFileAccess(false);settings.setAllowContentAccess(false);
    settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
    web.addJavascriptInterface(new Bridge(),"Handset");
    web.setWebChromeClient(new WebChromeClient(){
       @Override public boolean onShowFileChooser(WebView v, ValueCallback<android.net.Uri[]> cb, FileChooserParams p){
         if(upload!=null)upload.onReceiveValue(null);
         upload=cb;
         try{
           startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES,new String[]{"application/pdf","application/vnd.openxmlformats-officedocument.wordprocessingml.document"}),45);
         }catch(ActivityNotFoundException e){upload=null;cb.onReceiveValue(null);toast("请安装文件选择器");}
         return true;
       }
    });
    web.setWebViewClient(new WebViewClient(){
      @Override public boolean shouldOverrideUrlLoading(WebView w,WebResourceRequest r){
          return !Set.of(SITE+"/",SITE+"/demo").contains(r.getUrl().toString());
      }
      @Override public WebResourceResponse shouldInterceptRequest(WebView w,WebResourceRequest req){
         String p=req.getUrl().getEncodedPath();
         if(req.getUrl().toString().equals(SITE+p)&&p!=null){
           String name=p.equals("/")?"static/index.html":p.equals("/demo")?"offline.html":p.equals("/chart.js")?"vendor/echarts.min.js":p.matches("/static/[A-Za-z0-9_-]+\\.(js|css)")?p.substring(1):null;
           if(name!=null)try{
              String type=name.endsWith(".html")?"text/html":name.endsWith(".js")?"text/javascript":"text/css";
              return new WebResourceResponse(type,"UTF-8",200,"OK",Map.of("Content-Security-Policy","default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; worker-src 'self'; img-src 'self' data: blob:; base-uri 'none'; form-action 'none'; frame-src 'none'"),getAssets().open(name));
           }catch(IOException ignored){}
         }
         return new WebResourceResponse("text/plain","UTF-8",403,"Blocked",Map.of(),new ByteArrayInputStream(new byte[0]));
      }
    });
    web.loadUrl(SITE+"/");
 }
 void js(String code){runOnUiThread(()->{if(!isDestroyed())web.evaluateJavascript(code,null);});}
 void toast(String msg){runOnUiThread(()->Toast.makeText(this,msg,Toast.LENGTH_SHORT).show());}
 void resumeMonitor(){
   if(!Monitor.channelEnabled(this,Monitor.CHANNEL)||!Monitor.channelEnabled(this,Monitor.ALERT)){
     toast("请在系统通知设置中启用观潮的行情监测和交易与到价提示");
     return;
   }
   try {startForegroundService(new Intent(this,Monitor.class));}
   catch(IllegalStateException | SecurityException e){toast("系统限制后台监测，请在前台使用");}
 }
 void remember(boolean enabled){getSharedPreferences("monitor",MODE_PRIVATE).edit().putBoolean("resume",enabled).apply();}
 void toggle(){
   if(Monitor.running){remember(false);stopService(new Intent(this,Monitor.class));toast("已关闭后台监测");}
   else if(!Monitor.allowed(this))requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},10);
   else {resumeMonitor();}
 }
 public final class Bridge {
   @JavascriptInterface public void installVerified(){
     calls.execute(()->{
       try{
         String response=Monitor.engine.callAttr("request","POST","/api/update/install","").toString();
         JSONArray result=new JSONArray(response);
         if(result.getInt(0)!=200)throw new IOException();
         Updates.open(Main.this,result.getJSONObject(1));
       }catch(Exception e){toast("未能验证安装包，请重新检查更新");}
     });
   }
   @JavascriptInterface public boolean autoStart(){return getSharedPreferences("monitor",MODE_PRIVATE).getBoolean("resume",false);}
   @JavascriptInterface public void autoMonitor(boolean enabled){runOnUiThread(()->{
     if(enabled&&!Monitor.allowed(Main.this)){requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},12);return;}
     remember(enabled);
     if(enabled&&!Monitor.running)resumeMonitor();
     toast(enabled?"下次打开时自动开启后台监测":"已取消自动开启");
   });}
   @JavascriptInterface public void windPortal(){
     runOnUiThread(()->{
       try{ startActivity(new Intent(Intent.ACTION_VIEW,android.net.Uri.parse("https://market.windalice.com/#/user/overview"))); }
       catch(ActivityNotFoundException ignored){toast("请使用浏览器打开 market.windalice.com");}
     });
   }
   @JavascriptInterface public boolean active(){return Monitor.running;}
   @JavascriptInterface public void monitor(){runOnUiThread(()->toggle());}
   @JavascriptInterface public void permit(){if(!Monitor.allowed(Main.this))runOnUiThread(()->requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},11));}
   @JavascriptInterface public void printPage(){
     runOnUiThread(()->((PrintManager)getSystemService(PRINT_SERVICE)).print("观潮执行卡",web.createPrintDocumentAdapter("观潮执行卡"),null));
   }
   @JavascriptInterface public void save(String json){
     if(json.length()>4000000)return;
     export=json.getBytes(StandardCharsets.UTF_8);
     runOnUiThread(()->startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("application/json").putExtra(Intent.EXTRA_TITLE,json.contains("\"quotes\"")?"Guanchao-check.json":"Guanchao-plan.json"),44));
   }
   @JavascriptInterface public void send(int id,String method,String url,String data){
     if(!url.matches("/api/[a-zA-Z0-9/?=_-]{1,150}")||!Set.of("GET","POST","PUT","DELETE").contains(method)||data.length()>65536){
        js("mobileDone("+id+",[400,{detail:'请求无效'}])");return;
     }
     calls.execute(()->{
       String out;
       try{
         if(!Monitor.init.await(35,TimeUnit.SECONDS)||Monitor.engine==null)throw new IOException();
         String raw=Monitor.engine.callAttr("request",method,url,data).toString();
         out="JSON.parse("+JSONObject.quote(raw)+")";
       }catch(Exception e){out="[503,{detail:'本机引擎未就绪'}]";}
       js("window.mobileDone&&mobileDone("+id+","+out+")");
     });
   }
 }
 @Override public void onActivityResult(int request,int result,Intent data){
    super.onActivityResult(request,result,data);
    if(request==45&&upload!=null){
     android.net.Uri uri=result==RESULT_OK&&data!=null?data.getData():null;
     upload.onReceiveValue(uri!=null&&"content".equals(uri.getScheme())?new android.net.Uri[]{uri}:null);
     upload=null;return;
    }
    if(request==44&&result==RESULT_OK&&data!=null&&export!=null){
        try(OutputStream out=getContentResolver().openOutputStream(data.getData())){
          out.write(export);toast("研究计划已保存");
        }catch(Exception e){toast("未能保存");}
    }
    export=null;
 }
 @Override public void onRequestPermissionsResult(int id,String[] p,int[] r){
   super.onRequestPermissionsResult(id,p,r);
   if(id==10&&Monitor.allowed(this)&&!Monitor.running)resumeMonitor();
   if(id==12&&Monitor.allowed(this)){remember(true);if(!Monitor.running)resumeMonitor();}
   if((id==10||id==12)&&!Monitor.allowed(this))toast("通知未授权，后台监测未启动");
 }
 @Override protected void onStart(){
   super.onStart();Monitor.visible=true;Monitor.update();
   SharedPreferences prefs=getSharedPreferences("monitor",MODE_PRIVATE);
   if(!Monitor.running&&Monitor.allowed(this)&&prefs.getBoolean("resume",false))resumeMonitor();
   showTimeoutNotice(prefs);
 }
 private void showTimeoutNotice(SharedPreferences prefs){
   long paused=prefs.getLong(Monitor.TIMEOUT_AT,0);
   if(paused<=0||paused==prefs.getLong("timeoutAcknowledged",0))return;
   if(timeoutNotice!=null&&timeoutNotice.isShowing())return;
   String when=DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss",Locale.ROOT)
     .withZone(ZoneId.of("Asia/Shanghai")).format(Instant.ofEpochMilli(paused));
   timeoutNotice=new AlertDialog.Builder(this)
     .setTitle("后台监测曾中断")
     .setMessage("北京时间 "+when+"，系统因运行时限暂停了后台监测。期间可能漏掉买卖提醒，请核对最新报价、计划和持仓。\n\n"
       +"若顶部显示“后台监测”，请点按开启并允许通知。显示“停止后台”表示后台服务已启动。")
     .setPositiveButton("知道了",(dialog,which)->prefs.edit().putLong("timeoutAcknowledged",paused).apply())
     .show();
 }
 @Override protected void onStop(){Monitor.visible=false;Monitor.update();super.onStop();}
 @Override protected void onDestroy(){
   if(timeoutNotice!=null)timeoutNotice.dismiss();
   calls.shutdownNow();web.destroy();super.onDestroy();
 }
 @Override public void onBackPressed(){
    if(web.canGoBack())web.goBack();
    else web.evaluateJavascript("typeof phoneBack==='function' && phoneBack()",x->{if(!"true".equals(x))moveTaskToBack(true);});
 }
}
