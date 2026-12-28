"""Exercise the native installer, startup and restart with a temporary home and a real loopback-only server."""
import http.client
import json
import os
import pty
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import time
import venv
from pathlib import Path

assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform=="linux"
root = Path(__file__).resolve().parents[1]
os.chdir(root)
os.umask(0o077)
with tempfile.TemporaryDirectory() as tmp:
    # Use exact installed dependencies read-only through a disposable virtual environment.
    home = Path(tmp)
    base = home / ".local/share/portable-forensics-beta"
    virtual = base / "env"
    v = venv.EnvBuilder(with_pip=False, symlinks=True)
    v.create(virtual)
    packages = list(virtual.glob("lib/python*/site-packages"))[0]
    (packages/"offline.pth").write_text("\n".join(d for d in sys.path if d.endswith("site-packages"))+"\n")
    env = dict(HOME=tmp, LANG="C.UTF-8", PATH="/usr/bin:/bin", PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    command = ["/bin/sh", "run-linux.sh", "solo"]
    secret=secrets.token_urlsafe(25)

    def interact(action, answers):
        pid, fd = pty.fork()
        if not pid:
            os.execve("/bin/sh", command+[action], env)
        output = b""
        try:
            for answer in answers:
                while b" > " not in output:
                    assert select.select([fd],[],[],25)[0], "Prompt timed out"
                    output += os.read(fd,4096)
                output = output.split(b" > ",1)[1]
                os.write(fd,(answer+"\n").encode())
            deadline=time.monotonic()+25
            while time.monotonic()<deadline:
                child, rc=os.waitpid(pid,os.WNOHANG)
                if child:
                    pid=None
                    assert os.waitstatus_to_exitcode(rc)==0, f"{action} did not complete"
                    return
                time.sleep(.15)
            raise AssertionError("Installer did not finish")
        finally:
            if pid:
                os.kill(pid,signal.SIGKILL)
                os.waitpid(pid,0)
            os.close(fd)

    interact("setup",["Training Lab","Training Department","DEMO","Europe/London","Bench A,Bench B,Bench C","y","y","y","pilot","Lee","Example","",secret,secret])
    config = base/"state/site.json"
    assert json.loads(config.read_text())["name"]=="Training Lab"
    assert secret not in config.read_text()
    def run(action):
        return subprocess.run(command+[action], env=env, capture_output=True, timeout=35)
    assert run("check").returncode==0
    assert run("setup").returncode==0
    interact("settings",["Training Lab West","n","y","n"])
    site=json.loads(config.read_text())
    assert site["timezone"]=="Europe/London" and site["stations"]==["Bench A","Bench B","Bench C"]
    assert site["name"]=="Training Lab West" and not site["statistics"] and not site["signatures"]

    def request(path):
        client=http.client.HTTPConnection("127.0.0.1",8843,timeout=4)
        try:
            client.request("GET",path)
            response=client.getresponse()
            assert response.status==200
            return response.read()
        finally:
            client.close()

    for cycle in range(2):
        proc=subprocess.Popen(command+["serve"],env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+35
            output=b""
            while b"Uvicorn running on http://127.0.0.1:8843" not in output:
                assert proc.poll() is None and time.monotonic()<deadline,"Host could not start. Check local port 8843."
                if select.select([proc.stdout],[],[],.5)[0]:
                    output+=os.read(proc.stdout.fileno(),4096)
            assert json.loads(request("/health"))["schema"]==17
            assert b"Training Lab West" in request("/login")
            assert b"already running" in run("check").stderr
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=20)
    print("PASS native setup, private manager prompts, reconfiguration, HTTP health, exclusive host and restart")
