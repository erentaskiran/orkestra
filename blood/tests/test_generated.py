#!/usr/bin/env python3
"""Random passwords in 173 forms that the second reviewer of the reader wrote down, not its author.
Run: ORK_READ=<program> python3 -I blood/tests/test_generated.py -v

In most forms a rule finds the place of the value, so no password may show, whatever it looks like. For the forms in BY_LOOK there
is no such rule: there only the look of a word near a name counts, and the test takes passwords that look like one. SEEDS chooses
other passwords, COUNT how many for each form and seed."""
import json
import os
import random
import re
import shlex
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_reader import LETTERS, Reader, answer, call, opened

SETS = [LETTERS, LETTERS[:26], LETTERS + "!@#$%^&*-_=+.?", LETTERS + "\u00e9\u00fc\u00df\u011f\u015f\u0131\u00d6!\u0436\u6f22", "".join(map(chr, range(33, 127)))]
BY_LOOK = {"sentence", "docker cfg", "csv", "md table", "json value first", "printf >"}
PLACEHOLDER = re.compile(r"<.*>|\{.*\}|\$.*|\.\.?/.*")
SECRET_LOOK = re.compile(r"(?=\w*[a-z])(?=\w*[A-Z])(?=\w*\d)[A-Za-z0-9]{8,}")


def yaml_quoted(v):
    return "'" + v.replace("'", "''") + "'"


def in_address(v):
    return urllib.parse.quote(v, safe="")


def env_value(v):
    return v[0] not in "'\"#"


def no_quotes(v):
    return not set(v) & set("'\"\\")


def no_flag(v):
    return v[0] != "-"


def plain_yaml(v):
    return v[0] not in "'\"[]{}>|*&!%#`@,?:-~=" and not v.endswith(":") and " #" not in v and ": " not in v


TEXTS = {
    "dotenv export": (lambda v: f"export STRIPE_SECRET={v}\nPORT=1", env_value),
    "dotenv spaces": (lambda v: f"SMTP_PASSWORD = {v}\nPORT=1", env_value),
    "dotenv sq": (lambda v: f"JWT_SECRET='{v}'\nPORT=1", lambda v: "'" not in v and '\\' not in v),
    "dotenv crlf": (lambda v: f"ADMIN_PASS={v}\r\nPORT=1\r\n", env_value),
    "grep -n env": (lambda v: f"config/app.env:12:SESSION_SECRET={v}", env_value),
    "diff minus": (lambda v: f"@@ -1 +1 @@\n-  password: {json.dumps(v)}\n+  password: {json.dumps(v[::-1])}", None),
    "json pretty": (lambda v: json.dumps({"db":{"user":"a","password":v}},indent=2,ensure_ascii=False), None),
    "json ascii": (lambda v: json.dumps({"db":{"password":v}}), None),
    "json list of creds": (lambda v: json.dumps({"passwords":[v,"x"]}), None),
    "json nested obj": (lambda v: json.dumps({"password":{"value":v}}), None),
    "json key/value": (lambda v: json.dumps({"key":"DB_PASSWORD","value":v}), None),
    "json Name/Value aws": (lambda v: json.dumps([{"Name":"DB_PASSWORD","Value":v}],indent=2), None),
    "json value first": (lambda v: json.dumps({"value":v,"name":"DB_PASSWORD"}), None),
    "aws sts": (lambda v: json.dumps({"Credentials":{"AccessKeyId":"x","SecretAccessKey":v,"SessionToken":v[::-1]}},indent=4), None),
    "json in json in log": (lambda v: "2026 INFO body="+json.dumps(json.dumps({"password":v})), None),
    "json4": (lambda v: json.dumps(json.dumps(json.dumps(json.dumps({"token":v})))), None),
    "yaml plain": (lambda v: f"db:\n  password: {v}\n  port: 5", plain_yaml),
    "yaml sq": (lambda v: f"db:\n  password: {yaml_quoted(v)}\n  port: 5", None),
    "yaml block": (lambda v: f"db:\n  password: |\n    {v}\n  port: 5", None),
    "yaml fold": (lambda v: f"db:\n  password: >-\n    {v}\n  port: 5", None),
    "yaml next line": (lambda v: f"db:\n  password:\n    {json.dumps(v)}\n  port: 5", None),
    "yaml comment": (lambda v: f"  api_key: {json.dumps(v)} # prod key", None),
    "yaml list env": (lambda v: f"environment:\n  - POSTGRES_PASSWORD={v}\n  - A=1", env_value),
    "k8s single": (lambda v: f"env:\n- name: API_TOKEN\n  value: {yaml_quoted(v)}", None),
    "compose quoted": (lambda v: f"environment:\n  - {json.dumps('POSTGRES_PASSWORD='+v)}\n", None),
    "toml": (lambda v: f"[a]\nsecret_key = {json.dumps(v)}", None),
    "toml ml": (lambda v: f'[a]\npassword = """{v}"""\n', no_quotes),
    "ini colon": (lambda v: f"[client]\npassword: {v}\n", env_value),
    "properties": (lambda v: f"spring.datasource.password={v}\nserver.port=1", env_value),
    "xml attr": (lambda v: f'<add key="DbPassword" value="{v}" />', lambda v: not set(v)&set('"&<>')),
    "xml attr2": (lambda v: f'<user name="a" password="{v}"/>', lambda v: not set(v)&set('"&<>')),
    "xml el": (lambda v: f"<settings>\n  <password>{v}</password>\n</settings>", lambda v: not set(v)&set("<&>")),
    "py assign": (lambda v: f"SECRET_KEY = {v!r}\nDEBUG = 1", None),
    "py bytes": (lambda v: f"password = b{v!r}", lambda v: v.isascii()),
    "py fstr": (lambda v: f"token = f{v!r}", lambda v: not set(v)&set("{}")),
    "py annot": (lambda v: f"password: str = {v!r}", None),
    "py kw nl": (lambda v: f"connect(\n    host='a',\n    password={v!r},\n)", None),
    "py default": (lambda v: f"os.environ.get('DB_PASSWORD', {v!r})", None),
    "py setitem": (lambda v: f"os.environ['API_TOKEN'] = {v!r}", None),
    "py compare": (lambda v: f"if password == {v!r}: ok()", None),
    "py dataclass repr": (lambda v: f"Settings(host='a', password={v!r}, port=1)", None),
    "py SecretTuple": (lambda v: f"[('user', 'a'), ('password', {v!r})]", None),
    "environ repr": (lambda v: f"environ({{'HOME': '/x', 'API_KEY': {v!r}, 'A': '1'}})", None),
    "ts typed": (lambda v: f"const apiKey: string = {json.dumps(v)};", None),
    "ts or": (lambda v: f"const token = process.env.TOKEN || {json.dumps(v)};", None),
    "ts nullish": (lambda v: f"token: process.env.TOKEN ?? {json.dumps(v)},", None),
    "js template": (lambda v: f"const password = `{v}`;", lambda v: not set(v)&set("`\\$")),
    "js multi": (lambda v: f"const password =\n  {json.dumps(v)};", None),
    "go struct": (lambda v: f"Config{{User: \"a\", Password: {json.dumps(v)}}}", None),
    "go spew": (lambda v: f"{{User:a Password:{v} Port:5}}", lambda v: not set(v)&set("{}\"'\\")),
    "rust": (lambda v: f"let password = String::from({json.dumps(v)});", None),
    "rust dbg": (lambda v: f"Config {{ user: \"a\", password: Some({json.dumps(v)}) }}", None),
    "java setter": (lambda v: f"ds.setPassword({json.dumps(v)});", None),
    "java builder": (lambda v: f".password({json.dumps(v)})", None),
    "c define": (lambda v: f"#define DB_PASSWORD {json.dumps(v)}", None),
    "php define": (lambda v: f"define('DB_PASSWORD', {json.dumps(v)});", None),
    "php arr": (lambda v: f"'password' => {json.dumps(v)},", None),
    "ruby sym": (lambda v: f"{{:password=>{json.dumps(v)}, :a=>1}}", None),
    "hcl": (lambda v: f'variable "db_password" {{\n  default = {json.dumps(v)}\n}}', None),
    "tfvars": (lambda v: f'db_password = {json.dumps(v)}', None),
    "header cookie": (lambda v: f"Set-Cookie: sid={v}; Path=/", lambda v: ';' not in v),
    "header bearer": (lambda v: f"> Authorization: Bearer {v}\n> Host: a", None),
    "header token": (lambda v: f"authorization: token {v}", None),
    "header x": (lambda v: f"x-api-key: {v}\n", env_value),
    "headers dict": (lambda v: "{'Authorization': 'Bearer %s', 'A': 'b'}"%v, no_quotes),
    "url pw": (lambda v: f"DATABASE_URL=postgres://app:{in_address(v)}@db/x", None),
    "url raw": (lambda v: f"redis://:{v}@cache:6379/0", lambda v: not set(v)&set("'\"<>`/?#")),
    "url raw json": (lambda v: json.dumps({"url":f"amqp://u:{v}@h/v"}), lambda v: not set(v)&set("'\"<>`/?#\\") and v.isascii()),
    "url query": (lambda v: f"GET /cb?access_token={in_address(v)}&x=1 HTTP/1.1", None),
    "url query sig": (lambda v: f"https://x/y?api_key={in_address(v)}", None),
    "git remote": (lambda v: f"origin\thttps://oauth2:{in_address(v)}@gitlab.com/a/b.git (fetch)", None),
    "conn str": (lambda v: f"Server=a;User Id=sa;Password={v};Encrypt=1", lambda v: env_value(v) and ';' not in v),
    "conn dsn": (lambda v: f"host=a user=b password={v} dbname=c", env_value),
    "conn dsn q": (lambda v: f"host=a user=b password='{v}' dbname=c", lambda v: "'" not in v and '\\' not in v),
    "jdbc": (lambda v: f"jdbc:mysql://h/db?user=a&password={in_address(v)}", None),
    "netrc line": (lambda v: f"machine h login a password {v}", env_value),
    "sentence": (lambda v: f"The password is {v} for now", env_value),
    "sentence backtick": (lambda v: f"The password is `{v}`.", lambda v: '`' not in v),
    "sentence colon": (lambda v: f"Password: {v}", env_value),
    "sentence bold": (lambda v: f"**Password:** {v}", env_value),
    "sentence bold code": (lambda v: f"- **API key**: `{v}`", lambda v: '`' not in v),
    "md table": (lambda v: f"| password | {v} |", lambda v: '|' not in v and env_value(v)),
    "md table code": (lambda v: f"| `DB_PASSWORD` | `{v}` |", lambda v: not set(v)&set('|`')),
    "turkish": (lambda v: f"şifre: {v}", env_value),
    "bash -x": (lambda v: f"+ export DB_PASSWORD={shlex.quote(v)}\n+ DB_PASSWORD={shlex.quote(v)}", None),
    "declare -x": (lambda v: f'declare -x DB_PASSWORD="{v}"', no_quotes),
    "fish set": (lambda v: f"set -x DB_PASSWORD {shlex.quote(v)}", None),
    "ps args": (lambda v: f"root 1 0 app --db-password={v} --port 1", env_value),
    "ps args sp": (lambda v: f"root 1 0 app --db-password {v} --port 1", lambda v: env_value(v) and no_flag(v)),
    "argparse err": (lambda v: f"error: unrecognized arguments: --token {v}", lambda v: env_value(v) and no_flag(v)),
    "csv": (lambda v: f"user,password\nbob,{v}", lambda v: not set(v)&set(',"')),
    "colour": (lambda v: f"\x1b[32mpassword\x1b[0m: \x1b[33m{v}\x1b[0m", env_value),
    "colour quoted": (lambda v: f"\x1b[34m\"password\"\x1b[0m: \x1b[32m{json.dumps(v)}\x1b[0m", None),
    "npmrc": (lambda v: f"//registry.npmjs.org/:_authToken={v}", env_value),
    "docker cfg": (lambda v: json.dumps({"auths":{"r":{"auth":v}}}), None),
    "htdigest otp": (lambda v: f"client_secret: '{v}'", lambda v: "'" not in v and '\\' not in v),
    "plist": (lambda v: f"<key>Password</key>\n<string>{v}</string>", lambda v: not set(v)&set('<>&')),
    "sql": (lambda v: f"CREATE USER a WITH PASSWORD '{v}';", lambda v: "'" not in v and '\\' not in v),
    "sql ident": (lambda v: f"CREATE USER 'a'@'%' IDENTIFIED BY '{v}';", lambda v: "'" not in v and '\\' not in v),
    "encoded pct key": (lambda v: f"grant_type=password&client_secret={in_address(v)}&x=1", None),
    "graphql": (lambda v: f'login(email: "a", password: {json.dumps(v)}) {{ id }}', None),
    "printf kv arrow": (lambda v: f"password -> {v}", env_value),
    "printf kv eqeq": (lambda v: f"password=>{v}", env_value),
    "pytest assert": (lambda v: f"E   assert password == {v!r}", None),
}
COMMANDS = {
    "env prefix": (lambda v: f"PGPASSWORD={shlex.quote(v)} psql -h h -U u", None),
    "export dq": (lambda v: f'export API_KEY="{v}" && make', lambda v: not set(v)&set('"\\`$!')),
    "export ansi-c": (lambda v: "export API_KEY=$'%s'; make"%v.replace('\\','\\\\').replace("'","\\'"), None),
    "opt sq": (lambda v: f"app login --password {shlex.quote(v)} --yes", no_flag),
    "opt dq": (lambda v: f'app login --password "{v}" --yes', lambda v: not set(v)&set('"\\`$!')),
    "opt cont": (lambda v: f"app login \\\n  --password \\\n  {shlex.quote(v)} \\\n  --yes", no_flag),
    "opt cont2": (lambda v: f"app login \\\n  --user a \\\n  --password {shlex.quote(v)} \\\n  --yes", no_flag),
    "curl basic": (lambda v: f"curl -sS -u admin:{shlex.quote(v)} https://h/", None),
    "curl attached": (lambda v: f"curl -uadmin:{shlex.quote(v)} https://h/", None),
    "curl long": (lambda v: f"curl --user={shlex.quote('admin:'+v)} https://h/", None),
    "curl -su": (lambda v: f"curl -su {shlex.quote('admin:'+v)} https://h/", None),
    "curl hdr dq": (lambda v: f'curl -H "Authorization: Bearer {v}" https://h/', lambda v: not set(v)&set('"\\`$!')),
    "curl hdr private": (lambda v: f"curl -H {shlex.quote('PRIVATE-TOKEN: '+v)} https://h/", None),
    "curl json": (lambda v: "curl -XPOST h -d "+shlex.quote(json.dumps({"username":"a","password":v})), None),
    "curl json dq": (lambda v: 'curl -XPOST h -d "{\\"password\\": \\"%s\\"}"'%v,lambda v: not set(v)&set('"\\`$!')),
    "curl form": (lambda v: f"curl h -F {shlex.quote('password='+v)}", None),
    "curl urlenc": (lambda v: f"curl h --data-urlencode {shlex.quote('client_secret='+v)}", None),
    "curl cookie": (lambda v: f"curl -b {shlex.quote('session='+v)} h", None),
    "curl cookie hdr": (lambda v: f"curl -H {shlex.quote('Cookie: session='+v)} h", None),
    "curl url": (lambda v: f"curl https://bob:{in_address(v)}@h/x", None),
    "wget": (lambda v: f"wget --user=a --password={shlex.quote(v)} h", None),
    "heredoc env": (lambda v: f"cat > app.conf <<EOF\nHOST=a\nDB_PASSWORD={v}\nEOF", env_value),
    "heredoc json": (lambda v: "cat > a.json <<'EOF'\n"+json.dumps({"password":v,"a":1},indent=2)+"\nEOF", None),
    "heredoc yaml": (lambda v: "kubectl apply -f - <<EOF\nstringData:\n  password: "+json.dumps(v)+"\nEOF", None),
    "heredoc py": (lambda v: f"python3 - <<'PY'\nimport requests\nrequests.get('h', auth=('admin', 'x'), headers={{'X-Api-Key': {v!r}}})\nPY", None),
    "heredoc py assign": (lambda v: f"python3 - <<'PY'\npassword = {v!r}\nprint(1)\nPY", None),
    "heredoc ssh": (lambda v: f"ssh h <<'EOF'\nexport DB_PASSWORD={shlex.quote(v)}\nmake\nEOF", None),
    "py -c dq": (lambda v: f'python3 -c "login(password=\'{v}\')"', lambda v: not set(v)&set('"\'\\`$!')),
    "py -c esc": (lambda v: f'python3 -c "login(password=\\"{v}\\")"', lambda v: not set(v)&set('"\'\\`$!')),
    "node -e": (lambda v: "node -e "+shlex.quote(f"login({{password: {json.dumps(v)}}})"), None),
    "bash -c": (lambda v: "bash -c "+shlex.quote(f"TOKEN={shlex.quote(v)} ./x"), None),
    "ssh nested": (lambda v: "ssh h "+shlex.quote("sudo sh -c "+shlex.quote(f"DB_PASSWORD={shlex.quote(v)} ./x")), lambda v: v[0] not in "'\"\\"),
    "docker -e": (lambda v: f"docker run -d -e MYSQL_ROOT_PASSWORD={shlex.quote(v)} mysql:8", None),
    "docker --env=": (lambda v: f"docker run --env=MYSQL_ROOT_PASSWORD={shlex.quote(v)} mysql", None),
    "docker login": (lambda v: f"docker login -u me -p {shlex.quote(v)} ghcr.io", no_flag),
    "docker login long": (lambda v: f"docker login --username me --password={shlex.quote(v)} ghcr.io", None),
    "docker exec mysql": (lambda v: f"docker exec db mysql -uroot -p{shlex.quote(v)} -e 'select 1'", None),
    "mysqldump": (lambda v: f"mysqldump -u root -p{shlex.quote(v)} db > x.sql", None),
    "mysqladmin": (lambda v: f"mysqladmin -u root password {shlex.quote(v)}", no_flag),
    "redis -a": (lambda v: f"redis-cli -h h -a {shlex.quote(v)} ping", no_flag),
    "sshpass": (lambda v: f"sshpass -p{shlex.quote(v)} ssh u@h", None),
    "gh secret set": (lambda v: f"gh secret set DB_PASSWORD --body {shlex.quote(v)}", no_flag),
    "gh secret set -b": (lambda v: f"gh secret set DB_PASSWORD -b {shlex.quote(v)}", no_flag),
    "k8s secret literal": (lambda v: f"kubectl create secret generic x --from-literal=password={shlex.quote(v)}", None),
    "helm set": (lambda v: f"helm install x y --set db.password={shlex.quote(v)}", None),
    "helm set2": (lambda v: f"helm install x y --set {shlex.quote('a=1,db.password='+v)}", lambda v: ',' not in v),
    "terraform var": (lambda v: f"terraform apply -var {shlex.quote('db_password='+v)}", None),
    "aws configure": (lambda v: f"aws configure set aws_secret_access_key {shlex.quote(v)}", no_flag),
    "npm config": (lambda v: f"npm config set //registry.npmjs.org/:_authToken {shlex.quote(v)}", no_flag),
    "npm config=": (lambda v: f"npm config set //registry.npmjs.org/:_authToken={shlex.quote(v)}", None),
    "git clone": (lambda v: f"git clone https://x-access-token:{in_address(v)}@github.com/a/b", None),
    "git extraheader": (lambda v: f"git -c http.extraheader={shlex.quote('Authorization: Basic '+v)} fetch", None),
    "psql url": (lambda v: f"psql {shlex.quote('postgresql://a:'+in_address(v)+'@h/db')} -c 'select 1'", None),
    "psql kv": (lambda v: f"psql {shlex.quote('host=h password='+in_address(v)+' user=a')}", None),
    "openssl": (lambda v: f"openssl enc -aes-256-cbc -pass pass:{shlex.quote(v)} -in a", None),
    "openssl passin": (lambda v: f"openssl rsa -passin pass:{shlex.quote(v)} -in a", None),
    "openssl k": (lambda v: f"openssl enc -aes-256-cbc -k {shlex.quote(v)} -in a", no_flag),
    "echo stdin named": (lambda v: f"echo \"DB_PASSWORD={v}\" >> app.conf", lambda v: not set(v)&set('"\\`$!')),
    "echo sudo -S": (lambda v: f"echo {shlex.quote(v)} | sudo -S ls", no_flag),
    "printf >": (lambda v: f"printf 'password=%s\\n' {shlex.quote(v)} > app.conf", no_flag),
    "sed -i": (lambda v: f"sed -i 's|^DB_PASSWORD=.*|DB_PASSWORD={v}|' app.conf", lambda v: not set(v)&set("'|\\&")),
    "sql cmd": (lambda v: "psql -c "+shlex.quote(f"ALTER USER a WITH PASSWORD '{v}'"), lambda v: "'" not in v and '\\' not in v),
    "htpasswd": (lambda v: f"htpasswd -b f user {shlex.quote(v)}", no_flag),
    "7z -p": (lambda v: f"7z x -p{shlex.quote(v)} a.7z", None),
    "vault put": (lambda v: f"consul kv put app/db_password {shlex.quote(v)}", no_flag),
    "curl hdr concat": (lambda v: "curl -H 'Authorization: Bearer '"+shlex.quote(v)+" h", None),
    "var concat": (lambda v: "DB_PASSWORD='ab'"+shlex.quote(v)+" ./x", None),
    "arr": (lambda v: f"ARGS=(--password {shlex.quote(v)} --yes); app \"${{ARGS[@]}}\"", no_flag),
    "powershell": (lambda v: f"pwsh -c \"\\$env:API_KEY='{v}'; ./x\"", lambda v: not set(v)&set("'\"\\`$!")),
}


def pieces(value):
    return {x[i:i + 4] for x in (value, json.dumps(value)[1:-1]) for i in range(len(x) - 3)}


class Generated(Reader):
    def pick(self, rnd, name, fits):
        while True:
            letters = LETTERS if name in BY_LOOK else rnd.choice(SETS)
            value = "".join(rnd.choice(letters) for _ in range(rnd.choice([8, 10, 12, 16, 20, 24, 32, 40])))
            if (not fits or fits(value)) and not PLACEHOLDER.fullmatch(value) and (name not in BY_LOOK or SECRET_LOOK.fullmatch(value)):
                return value

    def check(self, forms, records, shown):
        """No four letters of a password in a row may show, but for those that stand in its form."""
        cases = []
        for seed in os.environ.get("SEEDS", "1,2,3").split(","):
            rnd = random.Random(int(seed))
            for name, (form, fits) in forms.items():
                values = [self.pick(rnd, name, fits) for _ in range(int(os.environ.get("COUNT", "10")))]
                cases += [(name, value, form(value), form("\0")) for value in values]
        got = shown(self.events(opened(self.file(b"".join(records(i, text) for i, (_, _, text, _) in enumerate(cases))))))
        left = [(name, text, now) for (name, value, text, empty), now in zip(cases, got, strict=True)
                if any(x in now and x not in empty + "[hidden]" for x in pieces(value))]
        self.assertEqual(left[:3], [], f"{len(left)} of {len(cases)} show: {sorted({x[0] for x in left})}")

    def test_texts(self):
        self.check(TEXTS, lambda i, text: call(i, "make") + answer(i, text), lambda got: [e["out"] for e in got if e["k"] == "done"])

    def test_commands(self):
        self.check(COMMANDS, call, lambda got: [e.get("cmd", "") for e in got if e["k"] == "call"])


if __name__ == "__main__":
    unittest.main()
