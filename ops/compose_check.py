"""Test the committed app in an isolated Compose project with synthetic inputs."""
import argparse, io, json, os, subprocess, tempfile, time, uuid, zipfile
from pathlib import Path

MOCK = """
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n=int(self.headers.get('Content-Length',0))
        if self.path!='/v1/detect' or not 0<n<4000000 or self.rfile.read(n)[:2]!=b'\\xff\\xd8':
            return self.send_error(400)
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(b'{"count":0,"boxes":[],"model":"compose-mock","inference_ms":1}')
    def log_message(self,*args):pass
ThreadingHTTPServer(('0.0.0.0',8081),Handler).serve_forever()
"""
PROBE = """
import sys,json,sqlite3,urllib.request as u
base='http://web:8080/'
def get(path):
    with u.urlopen(base+path,timeout=5) as r:return r.read()
s=json.loads(get('api/status'))
assert s['camera_online'] and s['inference_state']=='running' and s['model']=='compose-mock'
assert s['raw_count']==0 and not s['history']['write_error'] and s['frame_age_seconds']<3
assert get('snapshot.jpg').startswith(b'\\xff\\xd8')
clips=json.loads(get('api/recordings'))
with sqlite3.connect('file:/data/history/history.sqlite3?mode=ro',uri=True) as db:
    row=list(db.execute('select ts,observed_at,state,raw_count from observations where raw_count=0 order by ts desc limit 1').fetchone())
    a,b=clips[-1]
    if len(sys.argv)>1:
        past=json.loads(sys.argv[1])
        a,b=past['clip']
        assert [a,b] in clips and clips[-1][1]>b
        assert row[0]>past['row'][0]
        assert list(db.execute('select ts,observed_at,state,raw_count from observations where ts=?',(past['row'][0],)).fetchone())==past['row']
    with u.urlopen(u.Request(base+f'recordings/{a}-{b}.mp4',headers={'Range':'bytes=0-31'}),timeout=5) as r:
        assert r.status==206 and r.read()[4:8]==b'ftyp'
print(json.dumps(dict(row=row,clip=[a,b],latest=clips[-1][1])))
"""

def capture(compose,folder):
    import ipaddress
    from playwright.sync_api import sync_playwright
    container=compose("ps","-q","web",capture=True).strip()
    network,=json.loads(subprocess.check_output(["docker","inspect",container]))[0]["NetworkSettings"]["Networks"].values()
    addr=ipaddress.IPv4Address(network["IPAddress"])
    if not addr.is_private:
        raise SystemExit("Expected isolated Web network")
    folder.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome")
        page=browser.new_page(viewport={"width":1440,"height":960})
        page.goto(f"http://{addr}:8080/",wait_until="domcontentloaded")
        for state,service in [("empty",None),("yolo-offline","mock"),("camera-offline","publish")]:
            if service:
                compose("stop",service)
            page.wait_for_function("""async mode => {
                const s=await (await fetch('/api/status',{cache:'no-store'})).json();
                const n=document.querySelector('#count')?.textContent.trim();
                if(mode==='empty')return s.camera_online && s.raw_count===0 && n==='0';
                return s.raw_count===null && n==='—' &&
                    (mode==='camera-offline' ? !s.camera_online : s.camera_online && s.inference_state==='degraded');
            }""",arg=state,timeout=60000,polling=1000)
            page.wait_for_timeout(1200)
            page.screenshot(path=str(folder/(state+".png")))
            print("PASS dashboard",state,flush=True)
        browser.close()


def main(repo,config_only,screenshots=None):
    repo=repo.resolve()
    git=["git","-c","safe.directory="+repo.as_posix(),"-C",str(repo)]
    revision=subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()
    files=subprocess.check_output(git+["archive","--format=zip",revision,"backend","frontend",
        "recorder","docker-compose.yaml",".dockerignore"])
    name="sltest"+uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        with zipfile.ZipFile(io.BytesIO(files)) as z:z.extractall(d)
        (d/".env").write_text("CAMERA_RTSP_URL=rtsp://source:8554/sample\nYOLO_API_URL=http://mock:8081/v1/detect\nYOLO_API_KEY=synthetic\n")
        extra={"services":{
            "source":{"image":"bluenviron/mediamtx:1.9.3"},
            "publish":{"build":{"context":".","dockerfile":"recorder/Dockerfile"},
                "command":["ffmpeg","-nostdin","-loglevel","error","-re","-f","lavfi","-i",
                "testsrc2=size=320x240:rate=5","-c:v","libx264","-threads","1","-preset","ultrafast",
                "-tune","zerolatency","-g","5","-f","rtsp","-rtsp_transport","tcp","rtsp://source:8554/sample"],
                "depends_on":["source"],"restart":"on-failure"},
            "mock":{"image":"python:3.12-slim","command":["python","-c",MOCK]},
            "relay":{"depends_on":["publish"]}}}
        (d/"extra.json").write_text(json.dumps(extra))
        (d/"local.yaml").write_text("services:\n  web:\n    ports: !override []\n")
        env={k:v for k,v in os.environ.items() if not k.startswith(("COMPOSE_","CAMERA_","YOLO_"))}
        def compose(*args,capture=False,timeout=900):
            return subprocess.run(["docker","compose","-p",name,"-f","docker-compose.yaml","-f","extra.json",
                "-f","local.yaml",*args],cwd=d,env=env,check=True,text=True,
                capture_output=capture,timeout=timeout).stdout
        cfg=json.loads(compose("config","--format","json",capture=True))
        services=cfg["services"]
        if (cfg["name"]!=name or any(s.get("ports") for s in services.values()) or
            services["relay"]["environment"]["MTX_PATHS_CAM_SOURCE"]!="rtsp://source:8554/sample" or
            services["core"]["environment"]["YOLO_API_URL"]!="http://mock:8081/v1/detect" or
            set(cfg["volumes"])!={"history","recordings"} or
            any(v.get("external") or not v["name"].startswith(name+"_") for v in cfg["volumes"].values())):
            raise SystemExit("Unsafe Compose project")
        print("Isolated Compose config PASS",revision,name,flush=True)
        if config_only:return
        def sample(*args):
            for _ in range(36):
                try:
                    return json.loads(compose("exec","-T","core","python","-c",PROBE,*args,capture=True,timeout=18))
                except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                    time.sleep(4)
            compose("ps")
            compose("logs","--tail","15","source","publish","mock","core","recorder","relay")
            raise SystemExit("No successful camera, inference, SQLite and MP4 sample")
        try:
            compose("up","--build","-d")
            first=sample()
            print("Before",first,flush=True)
            compose("down")
            compose("up","-d")
            print("After",sample(json.dumps(first)),flush=True)
            if screenshots:
                capture(compose,screenshots)
        finally:
            compose("down","--volumes","--rmi","local")
        print("PASS synthetic Compose rebuild, persisted row and old clip, new data")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("repo",type=Path)
    p.add_argument("--config-only",action="store_true")
    p.add_argument("--screenshots",type=Path,help="Capture synthetic UI states on a Linux Docker host")
    args=p.parse_args()
    main(args.repo,args.config_only,args.screenshots)
