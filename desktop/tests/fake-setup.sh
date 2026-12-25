here=$(dirname "$0")
has() { [ -e "$here/$1" ]; }
is() { if has "$1"; then echo true; else echo false; fi; }
no() { echo "$2" >&2; exit "$1"; }
need() { printf '{"id":"%s","ok":%s,"text":"%s: %s","fix":"install %s"}' "$1" "$(is "$1")" "$1" "$(is "$1")" "$1"; }

version() { if has version; then cat "$here/version"; else echo 0.8.0; fi; }
unit="$here/ork-loop-runner.service"
advice="To go on with that ork, let a wrapper in ~/.local/bin/ork start it; --anyway installs this one beside it."

case "$1" in
install)
    if [ "$2" != --anyway ]; then
        has other && no 3 "REFUSED: $unit starts another ork, /src/cli/ork.py. $advice"
        has db && ! has version && no 3 "REFUSED: another ork made $here/ork.db; two orks must not work on one database. $advice"
    fi
    has moved && no 3 "REFUSED: systemd has ork-loop-runner.service from /etc/x, not from $unit; ork changes nothing."
    has broken && no 1 "ork-loop-runner.service did not start with ork 0.9.0. The unit files of the version before are back; the old version runs again. The reason stands in \`journalctl --user -u ork-loop-runner.service\`."
    echo 0.9.0 >"$here/version"
    if has other || ! has on; then echo "ork 0.9.0 is installed in $here/0.9.0"
    else echo "wrote $unit"; echo "ork 0.9.0 is installed; the runner runs it"; fi
    ;;
setup)
    repo=
    if has folder; then
        landing=local; has pr && landing=pr
        repo="{\"job\":\"myapp\",\"repo\":\"$(cat "$here/folder")\",\"landing\":\"$landing\",\"suite\":\"$(cat "$here/suite")\",\"setup\":\"\",\"ready\":$(is ready)}"
    fi
    other=null; has other && other='"/src/ork.py"'
    cat <<J
{"format":1,"version":"$(version)","path":"/x/ork.py","needs":[$(need git),$(need socat),$(need claude),$(need identity)],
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
    bad*) no 3 "REFUSED: Claude refuses this token ($token); nothing was changed" ;;
    half*) : >"$here/token"; no 1 "the token is in $here/token, but setting loop.auth_token_file failed; run \`ork token\` again to complete it" ;;
    *) no 1 "claude gave no good answer, exit 1 (API Error: Connection error.); nothing was changed, try again" ;;
    esac
    ;;
gh-login) echo '{"code":"WDJB-MJHT","url":"https://github.com/login/device"}'; : >"$here/login" ;;
plan-new) has job && no 2 "ork: job myapp exists"; : >"$here/job" ;;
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
plan-move) has goal || no 3 "REFUSED: myapp cannot go to next: missing done_cond (ork plan-set)" ;;
preflight) [ "$(cat "$here/suite")" = ./test.sh ] || no 1 "PREFLIGHT FAILED"; : >"$here/ready" ;;
service)
    has other && no 3 "REFUSED: $unit starts another ork, /src/cli/ork.py; ork changes nothing."
    case "$2" in
    on) echo "ok   round green"; echo "the runner is on: ork-loop-runner.service"; : >"$here/check"; : >"$here/on" ;;
    off) rm "$here/on"; echo "the runner is off: ork-loop-runner.service" ;;
    esac
    ;;
*) no 2 "ork: error: argument cmd: invalid choice: '$1'" ;;
esac
