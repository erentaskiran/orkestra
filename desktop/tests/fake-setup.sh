here=$(dirname "$0")
has() { [ -e "$here/$1" ]; }
is() { if has "$1"; then echo true; else echo false; fi; }
no() { echo "$2" >&2; exit "$1"; }
need() { printf '{"id":"%s","ok":%s,"text":"%s: %s","fix":"install %s"}' "$1" "$(is "$1")" "$1" "$(is "$1")" "$1"; }

case "$1" in
setup)
    repo=
    if has folder; then
        landing=local; has pr && landing=pr
        repo="{\"job\":\"myapp\",\"repo\":\"$(cat "$here/folder")\",\"landing\":\"$landing\",\"suite\":\"$(cat "$here/suite")\",\"setup\":\"\",\"ready\":$(is ready)}"
    fi
    other=null; has other && other='"/src/ork.py"'
    cat <<J
{"format":1,"version":"0.9.0","path":"/x/ork.py","needs":[$(need git),$(need socat),$(need claude),$(need identity)],
"token":{"set":$(is token),"since":null,"refused":$(is refused),"text":null},
"github":{"gh":$(is gh),"login":$(is login),"text":null,"fix":null},
"runner":{"on":$(is on),"check":$(is check),"failed":[],"other":$other,"check_rounds":10,"check_round_usd":0.5},
"budget":{"round_usd":5,"loop_usd":20,"daily_usd":null},"queued":0,"repos":[$repo]}
J
    ;;
token)
    read -r token
    case "$token" in
    good*) : >"$here/token"; rm -f "$here/refused" ;;
    bad*) no 3 "ork: Claude refuses this token ($token)" ;;
    *) no 1 "ork: Claude gave no answer" ;;
    esac
    ;;
gh-login) echo '{"code":"WDJB-MJHT","url":"https://github.com/login/device"}'; : >"$here/login" ;;
plan-new) has job && no 1 "ork: job myapp exists"; : >"$here/job" ;;
plans) echo "draft  myapp | Work in myapp | 0/0 merged" ;;
plan-set)
    for a; do
        case "$a" in
        --repo=*) echo "${a#*=}" >"$here/folder" ;;
        --suite=*) echo "${a#*=}" >"$here/suite" ;;
        --done-cond=*) : >"$here/goal" ;;
        esac
    done
    ;;
plan-move) has goal || no 1 "REFUSED: myapp cannot go to next: missing done_cond (ork plan-set)" ;;
preflight) [ "$(cat "$here/suite")" = ./test.sh ] || no 1 "PREFLIGHT FAILED"; : >"$here/ready" ;;
service)
    has other && no 3 "REFUSED: the service belongs to another ork"
    case "$2" in
    on) echo "ok   round green"; : >"$here/check"; : >"$here/on" ;;
    off) rm "$here/on" ;;
    esac
    ;;
*) no 2 "ork: error: argument cmd: invalid choice: '$1'" ;;
esac
