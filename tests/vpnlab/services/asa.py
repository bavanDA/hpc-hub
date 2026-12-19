"""The lab's AnyConnect quirks gateway (asa.example.edu): what a Cisco ASA does that ocserv never does on command.
It answers the XML sign-in (aggregate-auth) and nothing else; the tunnel is always a real ocserv's.

Modes (POST /ctl/mode {"mode": ...}):
- redirect: POST / answers 302 to vpn4.example.edu, the real ocserv with the browser sign-in (Yale's load balancer
  hands access.yale.edu sign-ins to vpn3..6; urllib turns a 302 POST into a GET, which the ASA refuses)
- error-cookie: the sso-v2 sign-in, whose page sets the error cookie (acSamlv2Error) instead of the token
- malformed-xml: the first answer is cut off half way through
- portal-html: the first answer is a web page (a portal), not XML
- slow:N: every answer waits N s first"""

import time

from common import Handler, env, forever, serve

NAME = "asa"
HOST = env("LAB_ASA_HOST", "asa.example.edu")
TARGET = env("LAB_ASA_TARGET", "https://vpn4.example.edu/")
MODE = {"mode": "redirect"}
SEEN: list[dict] = []

SSO_FORM = """<?xml version="1.0" encoding="UTF-8"?>
<config-auth client="vpn" type="auth-request" aggregate-auth-version="2">
<opaque is-for="sg"><tunnel-group>lab</tunnel-group><auth-method>single-sign-on-v2</auth-method></opaque>
<auth id="main"><title>Login</title><message>Please complete the authentication process in the browser.</message>
<sso-v2-login>https://{host}/sso/login</sso-v2-login>
<sso-v2-login-final>https://{host}/+CSCOE+/saml_ac_login.html</sso-v2-login-final>
<sso-v2-logout>https://{host}/sso/logout</sso-v2-logout>
<sso-v2-token-cookie-name>acSamlv2Token</sso-v2-token-cookie-name>
<sso-v2-error-cookie-name>acSamlv2Error</sso-v2-error-cookie-name>
<form><input type="sso" name="sso-token"></input></form></auth></config-auth>
"""


class Asa(Handler):
    NAME = NAME

    def wait(self) -> str:
        mode = MODE["mode"]
        if mode.startswith("slow:"):
            time.sleep(float(mode.split(":", 1)[1]))
        return mode

    def do_POST(self):
        if self.path_only.startswith("/ctl/"):
            data = self.json_in()
            if self.path_only == "/ctl/mode":
                MODE["mode"] = str(data.get("mode") or "redirect")
            elif self.path_only == "/ctl/reset":
                MODE["mode"] = "redirect"
                SEEN.clear()
            return self.send_json({"ok": True, "seen": SEEN})
        body = self.body().decode(errors="replace")
        SEEN.append({"method": "POST", "path": self.path, "kind": "reply" if "auth-reply" in body else "init"})
        mode = self.wait()
        if mode == "redirect":
            return self.redirect(TARGET)
        if mode == "malformed-xml":
            return self.send(200, SSO_FORM.format(host=HOST)[:180], "text/xml; charset=utf-8")
        if mode == "portal-html":
            return self.html("<!doctype html><html><body><h1>Portal</h1><p>Use the web portal.</p></body></html>")
        if "auth-reply" in body:  # nothing signs in here: the token never came, so the answer is an error
            return self.send(200, '<?xml version="1.0" encoding="UTF-8"?>\n<config-auth client="vpn" type="auth-'
                             'request"><error id="88" param1="" param2="">Login failed.</error></config-auth>',
                             "text/xml; charset=utf-8")
        return self.send(200, SSO_FORM.format(host=HOST), "text/xml; charset=utf-8")

    def do_GET(self):
        path = self.path_only
        SEEN.append({"method": "GET", "path": path})
        if path == "/health":
            return self.send(200, "ok")
        if path == "/ctl/seen":
            return self.send_json({"seen": SEEN, "mode": MODE["mode"]})
        self.wait()
        if path == "/sso/login":  # the identity provider said no: the ASA sets its error cookie and ends
            return self.redirect(f"https://{HOST}/+CSCOE+/saml_ac_login.html", headers=[
                ("Set-Cookie", "acSamlv2Error=Account%20locked; Path=/; Secure")])
        if path == "/+CSCOE+/saml_ac_login.html":
            return self.html("<!doctype html><html><body><p>Done.</p></body></html>")
        self.send(404, "not found")


def main() -> None:
    serve(Asa, int(env("LAB_ASA_PORT", "443")), env("LAB_CERT"), env("LAB_KEY"))
    forever()


if __name__ == "__main__":
    main()
