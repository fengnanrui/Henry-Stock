package local.guanchao;

import android.app.*;
import android.content.*;
import android.content.pm.ServiceInfo;
import android.os.*;
import android.net.*;
import android.service.notification.StatusBarNotification;
import com.chaquo.python.Python;
import com.chaquo.python.PyObject;
import com.chaquo.python.android.AndroidPlatform;
import java.io.*;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.concurrent.*;
import org.json.JSONObject;

public class Monitor extends Service {
 static final String CHANNEL="monitor", ALERT="price";
 // Leave room below the system limit for the foreground service and auto-groups.
 private static final int SIGNAL_LIMIT=40;
 static final String TIMEOUT_AT="timeoutAt";
 private static final String STOP="local.guanchao.STOP_MONITOR";
 private static volatile String watchState="正在启动买卖条件监测";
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
       update();
       init.countDown();
       String prior=new JSONObject(c.getSharedPreferences("desk",MODE_PRIVATE).getAll()).toString();
       engine.callAttr("start",root.getAbsolutePath(),prior,new Events(c));
     }catch(Exception e){android.util.Log.e("Guanchao","Engine startup",e);}
     finally{
       init.countDown();
       // The watch loop normally lives for the process lifetime.
       setWatchState(c,"监测引擎已停止，请重新打开观潮");
     }
   },"research").start();
 }
 public static final class Events {
    final Context c;
    Events(Context context){c=context;}
    public void session(String detail){setWatchState(c,detail);}
    public boolean push(int id,String msg){
        String title="观潮 · 交易提示";
        String summary=msg;
        // Put the action and observed price before the lock screen truncation.
        String[] parts=msg.split(" · ",6);
        if(parts.length==6 && (parts[5].equals("模拟计划") || parts[5].equals("模拟计划 · NAS"))
                && (parts[2].equals("买入观察") || parts[2].equals("卖出观察"))){
            title=parts[2]+" · "+parts[3];
            summary=(parts[5].endsWith(" · NAS")?"NAS 模拟 · ":"模拟 · ")+parts[1]+" · "+parts[4];
        }
        if(!channelEnabled(c,ALERT))return false;
        NotificationManager manager=c.getSystemService(NotificationManager.class);
        ArrayList<StatusBarNotification> signals=new ArrayList<>();
        for(StatusBarNotification n:manager.getActiveNotifications()){
            if(!isSignal(n))continue;
            if(n.getId()==id)return true;
            signals.add(n);
        }
        if(signals.size()>=SIGNAL_LIMIT){
            signals.sort(Comparator.comparingLong(StatusBarNotification::getPostTime)
                .thenComparingInt(StatusBarNotification::getId));
            for(int i=0;i<=signals.size()-SIGNAL_LIMIT;i++){
                manager.cancel("signal",signals.get(i).getId());
            }
        }
        if(!postAlert(c,"signal",id,title,summary,msg))return false;
        // notify() can return normally when Android drops a post at its quota.
        for(int attempt=0;attempt<6;attempt++){
            SystemClock.sleep(50);
            for(StatusBarNotification n:manager.getActiveNotifications()){
                if(n.getId()==id && isSignal(n))return true;
            }
        }
        return false;
    }
    private static boolean isSignal(StatusBarNotification n){
        return "signal".equals(n.getTag()) && ALERT.equals(n.getNotification().getChannelId());
    }
 }
 static boolean postAlert(Context c,String tag,int id,String title,String summary,String text){
   if(!channelEnabled(c,ALERT))return false;
   NotificationManager manager=c.getSystemService(NotificationManager.class);
   try{
     Notification redacted=builder(c,ALERT,"观潮 · 新提示","解锁查看详情").build();
     Notification alert=builder(c,ALERT,title,summary)
       .setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(redacted)
       .setStyle(new Notification.BigTextStyle().bigText(text)).build();
     manager.notify(tag,id,alert);
     return true;
   }catch(SecurityException denied){
     android.util.Log.w("Guanchao","系统通知不可用，信号已保存到本机");
     return false;
   }
 }
 static void update(){
    if(engine!=null)engine.callAttr("visible",running||visible,visible);
 }
 static boolean allowed(Context c){return c.checkSelfPermission("android.permission.POST_NOTIFICATIONS")==0;}
 static boolean channelEnabled(Context c,String id){
   NotificationManager manager=c.getSystemService(NotificationManager.class);
   NotificationChannel channel=manager.getNotificationChannel(id);
   return allowed(c)&&manager.areNotificationsEnabled()&&channel!=null&&
       channel.getImportance()!=NotificationManager.IMPORTANCE_NONE;
 }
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
 private static Notification watchNotification(Context c){
   PendingIntent stop=PendingIntent.getService(c,1,new Intent(c,Monitor.class).setAction(STOP),
     PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
   return builder(c,CHANNEL,"观潮 · 买卖条件监测",watchState)
      .setOnlyAlertOnce(true).setShowWhen(false)
      .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
      .addAction(new Notification.Action.Builder(null,"停止监测",stop).build()).build();
 }
 private static void setWatchState(Context c,String detail){
   if(detail.equals(watchState))return;
   watchState=detail;
   if(!running)return;
   // Serialize updates with stop so that a late network callback can't
   // recreate the persistent notification after the user ends the watch.
   c.getMainExecutor().execute(()->{
     if(running && channelEnabled(c,CHANNEL)){
       c.getSystemService(NotificationManager.class).notify(1,watchNotification(c));
     }
   });
 }
 @Override public int onStartCommand(Intent i,int flags,int id){
   if(i!=null && STOP.equals(i.getAction())){
     getSharedPreferences("monitor",MODE_PRIVATE).edit().putBoolean("resume",false).apply();
     running=false;
     stopForeground(STOP_FOREGROUND_REMOVE);
     stopSelf();
     return START_NOT_STICKY;
   }
   channels(this);
   if(!channelEnabled(this,CHANNEL) || !channelEnabled(this,ALERT)){
     stopSelf();
     return START_NOT_STICKY;
   }
   try{
     startForeground(1,watchNotification(this),ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
   }catch(IllegalStateException | SecurityException e){
     stopSelf();
     String msg="请打开观潮，在前台重新开启买卖条件监测。";
     postAlert(this,"service",2,"观潮 · 无法开启后台监测",msg,msg);
     return START_NOT_STICKY;
   }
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
