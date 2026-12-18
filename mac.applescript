on run
    set rootDir to read (path to resource "project.txt") as «class utf8»
    set deskURL to "http://127.0.0.1:8765/"
    try
        do shell script "/usr/bin/curl --noproxy '*' -fsS --max-time 2 " & deskURL & "api/tick | /usr/bin/grep -q MoneyEarn-"
        open location deskURL
    on error
        try
            set useService to false
            try
                do shell script "cd " & quoted form of rootDir & " && test -x .venv/bin/uvicorn && test -f local/desk.plist && /bin/launchctl bootstrap gui/$(/usr/bin/id -u) 'local/desk.plist'"
                set useService to true
            on error
                do shell script "cd " & quoted form of rootDir & " && /bin/zsh start.command </dev/null >>local/desktop.log 2>&1 &"
            end try
            repeat 70 times
                delay 0.5
                try
                    do shell script "/usr/bin/curl --noproxy '*' -fsS --max-time 2 " & deskURL & "api/tick | /usr/bin/grep -q MoneyEarn-"
                    if useService then open location deskURL
                    return
                end try
            end repeat
            display dialog "正在安装或启动。若没有打开浏览器，请在项目目录运行 start.command 查看详情。" buttons {"知道了"}
        on error
            display dialog "请保留项目目录，移动后重新运行 install-mac.command。" buttons {"知道了"}
        end try
    end try
end run
