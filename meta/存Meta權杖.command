#!/bin/zsh -f

# 使用 Mac 內建的 zsh，略過個人啟動設定，關閉指令追蹤，避免印出權杖。
unsetopt XTRACE VERBOSE
setopt EXTENDED_GLOB
export LC_ALL=C
umask 077

# 暫存檔只在通過檢查後建立。權杖留在程式內，不傳給其他指令當參數。
temp_file=''
unset meta_token

# 離開時清除記憶體中的變數、未寫完的暫存檔，以及剪貼簿。
# 即使格式錯誤、儲存失敗或按下 Control+C，也會嘗試清空剪貼簿。
cleanup() {
    local result=$1
    trap - EXIT
    unset meta_token
    if [[ -n $temp_file ]] && ! /bin/rm -f "$temp_file"; then
        print -u2 '暫存檔清理失敗。'
        result=1
    fi
    if ! /usr/bin/pbcopy </dev/null 2>/dev/null; then
        print -u2 '剪貼簿清空失敗，請手動複製一段無關文字。'
        result=1
    fi
    exit "$result"
}
trap 'cleanup $?' EXIT
trap 'exit 1' HUP INT TERM

# 只讀一次剪貼簿，移除頭尾空白和換行，保留中間的字元供檢查。
if ! meta_token=$(/usr/bin/pbpaste 2>/dev/null); then
    print -u2 '無法讀取剪貼簿，未儲存。'
    exit 1
fi
meta_token=${meta_token##[[:space:]]#}
meta_token=${meta_token%%[[:space:]]#}

# 只在本機檢查外觀，不連線驗證。接受 EA 開頭、後接 90 至 400 個英數字元。
# 不符合就直接結束，保留原有檔案。
length=${#meta_token}
if (( length < 92 || length > 402 )) || [[ $meta_token != EA* || $meta_token == *[^A-Za-z0-9]* ]]; then
    print -u2 '剪貼簿內容不像 Meta 權杖，未儲存。'
    exit 1
fi

# 確認家目錄路徑正常，拒絕跟隨設定路徑上的符號連結，以免存到別處。
config_dir="$HOME/.config"
token_dir="$config_dir/my-meta-ads"
target="$token_dir/token"
if [[ $HOME != /* || $HOME == / || -L $config_dir || -L $token_dir || -L $target || ( -e $target && ! -f $target ) ]]; then
    print -u2 '儲存路徑異常，未儲存。'
    exit 1
fi

# 只調整權杖專用資料夾。移除額外的存取權限，700 只允許自己進入和讀寫。
if ! /bin/mkdir -p "$token_dir" || [[ ! -O $token_dir ]] ||
   ! /bin/chmod -N "$token_dir" || ! /bin/chmod 700 "$token_dir"; then
    print -u2 '無法建立私人資料夾，未儲存。'
    exit 1
fi

# 在同一資料夾建立私人暫存檔。600 只允許自己讀寫，其他人沒有權限。
# 用 zsh 內建的 printf 寫入，不加換行。寫完才整份替換，避免留下半份權杖。
if ! temp_file=$(/usr/bin/mktemp "$token_dir/.token.XXXXXXXX") ||
   ! /bin/chmod -N "$temp_file" || ! /bin/chmod 600 "$temp_file" ||
   ! builtin printf '%s' "$meta_token" > "$temp_file" ||
   ! /bin/mv -f "$temp_file" "$target"; then
    print -u2 '權杖儲存失敗。'
    exit 1
fi

# 暫存檔已移到正式位置。畫面只顯示長度，結束時自動執行上面的清理步驟。
temp_file=''
print -r -- "權杖長度為 $length 個字元"
exit 0
