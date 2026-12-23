package local.guanchao;

import java.io.*;
import java.net.URL;
import java.util.Set;
import javax.net.ssl.HttpsURLConnection;

public final class Feed {
    static final Set<String> SOURCES=Set.of("datacenter-web.eastmoney.com","www.hkex.com.hk","www.nasdaqtrader.com","proxy.finance.qq.com","stock.quote.stockstar.com","www.legulegu.com","vip.stock.finance.sina.com.cn","hq.sinajs.cn","qt.gtimg.cn","web.ifzq.gtimg.cn","money.finance.sina.com.cn","query1.finance.yahoo.com","push2.eastmoney.com","push2his.eastmoney.com","push2ex.eastmoney.com");
    public static final class Reply {
        public final int status;
        public final byte[] body;
        private Reply(int status,byte[] body){this.status=status;this.body=body;}
    }

    public static Reply read(String url,String referer,int timeout) throws IOException {
        URL u=new URL(url);
        if(!"https".equals(u.getProtocol())||!SOURCES.contains(u.getHost())||u.getPort()!=-1)throw new IOException();
        HttpsURLConnection c=(HttpsURLConnection)u.openConnection();
        c.setConnectTimeout(timeout);c.setReadTimeout(timeout);
        c.setUseCaches(false);c.setInstanceFollowRedirects(false);
        c.setRequestProperty("User-Agent","Mozilla/5.0");
        if(!referer.isEmpty())c.setRequestProperty("Referer",referer);
        try{
            int status=c.getResponseCode();
            if(status<100||status>599)throw new IOException("Invalid HTTP status");
            // Let httpx classify rate limits separately from connection failures.
            if(status!=200)return new Reply(status,new byte[0]);
            try(InputStream stream=c.getInputStream()){
                byte[] bytes=stream.readNBytes(5000001);
                if(bytes.length>5000000)throw new IOException("Too large");
                return new Reply(status,bytes);
            }
        }finally{c.disconnect();}
    }

    // Only these two endpoints may receive an explicitly entered session key.
    public static int windCheck() throws IOException {
        HttpsURLConnection c=(HttpsURLConnection)new URL("https://mcp.windalice.com/skills/alice").openConnection();
        try {
            c.setInstanceFollowRedirects(false);c.setRequestMethod("HEAD");
            c.setConnectTimeout(5000);c.setReadTimeout(5000);
            return c.getResponseCode();
        } finally {c.disconnect();}
    }
    public static byte[] consult(String provider, String token, byte[] json) throws IOException {
        String endpoint;
        if ("wind".equals(provider)) endpoint="https://mcp.windalice.com/skills/alice";
        else if ("deepseek".equals(provider)) endpoint="https://api.deepseek.com/chat/completions";
        else throw new IOException();
        HttpsURLConnection c=(HttpsURLConnection)new URL(endpoint).openConnection();
        c.setConnectTimeout(9000);
        c.setReadTimeout(68000);
        c.setUseCaches(false);
        c.setInstanceFollowRedirects(false);
        c.setRequestMethod("POST");
        c.setDoOutput(true);
        c.setFixedLengthStreamingMode(json.length);
        c.setRequestProperty("Content-Type","application/json");
        c.setRequestProperty("Accept","application/json, text/event-stream");
        c.setRequestProperty("Authorization","Bearer "+token);
        try {
            try(OutputStream out=c.getOutputStream()){out.write(json);}
            int status=c.getResponseCode();
            ByteArrayOutputStream buf=new ByteArrayOutputStream();
            buf.write(status>>8);buf.write(status);
            if(status==200)try(InputStream in=c.getInputStream()){
                byte[] piece=new byte[8192];
                for(int n;(n=in.read(piece))!=-1;){
                    if(buf.size()+n>4000002)throw new IOException();
                    buf.write(piece,0,n);
                }
            } catch(IOException error){
                if(!"wind".equals(provider)||buf.size()<=2)throw error;
            }
            return buf.toByteArray();
        } finally {c.disconnect();}
    }
}
