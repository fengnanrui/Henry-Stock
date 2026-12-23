package local.guanchao;

import android.app.*;
import android.content.*;
import android.os.*;
import android.net.*;
import com.chaquo.python.Python;
import com.chaquo.python.PyObject;
import com.chaquo.python.android.AndroidPlatform;
import java.io.*;
import java.util.concurrent.*;
import org.json.JSONObject;

public class Monitor extends Service {
 static final String CHANNEL="monitor", ALERT="price";
 static final String TIMEOUT_AT="timeoutAt";
 static volatile boolean running,visible;
 static volatile PyObject engine;
 static final CountDownLatch init=new CountDownLatch(1);
 private static boolean started;

 static synchronized void boot(Context context){
   if(started)return;
   started=true;
   Context c=context.getApplicationContext();
   channels(c);
   try { c.getSystemService(ConnectivityManager.class).registerDefaultNetworkCallback(new ConnectivityManager.NetworkCallback(){
     private long notified=-5000;
     @Override public void onAvailable(Network n){
       if(engine!=null && SystemClock.elapsedRealtime()-notified>=5000){
         notified=SystemClock.elapsedRealtime();
         engine.callAttr("reconnected");
       }
     }
   }); } catch (RuntimeException e) {android.util.Log.w("Guanchao","Network callback unavailable, using timed retries");}
   new Thread(()->{
     try{
       File root=c.getFilesDir();
       try(InputStream in=c.getAssets().open("sessions.json");FileOutputStream out=new FileOutputStream(new File(root,"sessions.json"))){
         in.transferTo(out);
       }
       Python.start(new AndroidPlatform(c));
       engine=Python.getInstance().getModule("handset");
       init.countDown();
       String prior=new JSONObject(c.getSharedPreferences("desk",MODE_PRIVATE).getAll()).toString();
       engine.callAttr("start",root.getAbsolutePath(),prior,new Events(c));
     }catch(Exception e){android.util.Log.e("Guanchao","Engine startup",e);}
     finally{init.countDown();}
   },"research").start();
 }
 public static final class Events {
    final Context c;
    Events(Context context){c=context;}
    public boolean push(int id,String msg){
        String title="观潮 · 交易提示";
        String summary=msg;
        // Put the action and observed price before the lock screen truncation.
        String[] parts=msg.split(" · ",6);
        if(parts.length==6 && parts[5].equals("模拟计划")
                && (parts[2].equals("买入观察") || parts[2].equals("卖出观察"))){
            title=parts[2]+" · "+parts[3];
            summary="模拟 · "+parts[1]+" · "+parts[4];
        }
        return postAlert(c,"signal",id,title,summary,msg);
    }
 }
 static boolean postAlert(Context c,String tag,int id,String title,String summary,String text){
   if(!allowed(c))return false;
   NotificationManager manager=c.getSystemService(NotificationManager.class);
   NotificationChannel channel=manager.getNotificationChannel(ALERT);
   if(!manager.areNotificationsEnabled()||channel==null||
      channel.getImportance()==NotificationManager.IMPORTANCE_NONE)return false;
   try{
     Notification alert=builder(c,ALERT,title,summary)
       .setStyle(new Notification.BigTextStyle().bigText(text)).build();
     manager.notify(tag,id,alert);
     return true;
   }catch(SecurityException denied){
     android.util.Log.w("Guanchao","系统通知不可用，信号已保存到本机");
     return false;
   }
 }
 static void update(){
    if(engine!=null)engine.callAttr("visible",running||visible);
 }
 static boolean allowed(Context c){return c.checkSelfPermission("android.permission.POST_NOTIFICATIONS")==0;}
 static Notification.Builder builder(Context c,String channel,String title,String detail){
   return new Notification.Builder(c,channel).setSmallIcon(R.drawable.logo).setContentTitle(title).setContentText(detail)
      .setContentIntent(PendingIntent.getActivity(c,0,new Intent(c,Main.class),PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT))
      .setAutoCancel(channel.equals(ALERT)).setOngoing(channel.equals(CHANNEL));
 }
 static void channels(Context c){
   NotificationManager manager=c.getSystemService(NotificationManager.class);
   manager.createNotificationChannel(new NotificationChannel(CHANNEL,"行情监测",NotificationManager.IMPORTANCE_LOW));
   manager.createNotificationChannel(new NotificationChannel(ALERT,"交易与到价提示",NotificationManager.IMPORTANCE_HIGH));
 }
 @Override public int onStartCommand(Intent i,int flags,int id){
   channels(this);
   startForeground(1,builder(this,CHANNEL,"观潮 · 监测中","点击返回买卖提示，关闭后台监测可节省电量").build());
   getSystemService(NotificationManager.class).cancel("service",2);
   running=true;boot(this);update();return START_NOT_STICKY;
 }
 @Override public void onTimeout(int startId,int fgsType){
   stopSelf();
   // Keep the interruption visible on the next launch even if notifications are blocked.
   getSharedPreferences("monitor",MODE_PRIVATE).edit().putLong(TIMEOUT_AT,System.currentTimeMillis()).apply();
   String msg="系统后台运行时限已到，请打开观潮确认并重新开启后台监测。";
   postAlert(this,"service",2,"观潮 · 后台监测已暂停",msg,msg);
 }
 @Override public void onDestroy(){running=false;update();super.onDestroy();}
 @Override public IBinder onBind(Intent intent){return null;}
}
