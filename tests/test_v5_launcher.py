import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('launcher',['start.py'])
def test_launcher_allocates_isolated_port_and_serves_only_workbench(launcher, tmp_path):
    home = tmp_path / 'data'
    log = tmp_path / 'startup.log'
    env = {**os.environ,'PYTHONPATH':str(ROOT/'src'),'PYTHONIOENCODING':'utf-8'}
    with log.open('w',encoding='utf-8') as stream:
        process = subprocess.Popen([sys.executable,str(ROOT/launcher),'--home',str(home),'--port','0']+['--no-browser'],
            env=env,stdout=stream,stderr=stream,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            deadline = time.monotonic()+15
            port = None
            while time.monotonic()<deadline and process.poll() is None:
                match = re.search(r'http://127\.0\.0\.1:(\d+)/docs',log.read_text(encoding='utf-8'))
                if match:
                    port = int(match[1])
                    break
                time.sleep(.05)
            assert port,log.read_text(encoding='utf-8')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            health = None
            while time.monotonic()<deadline:
                try:
                    with opener.open(f'http://127.0.0.1:{port}/health',timeout=1) as response:
                        health = json.load(response)
                    break
                except OSError:
                    time.sleep(.05)
            from stability_hub import __version__
            assert health and health['delivery_state']=='release' and health['version']==__version__
            with opener.open(f'http://127.0.0.1:{port}/api/v1/projects',timeout=2) as response:
                assert json.load(response) == []
            with opener.open(f'http://127.0.0.1:{port}/',timeout=2) as response:
                assert response.url.endswith('/workbench/')
                assert '<title>稳研工作台</title>' in response.read().decode('utf-8')
            for retired in ('/legacy', '/app.html', '/assets/worksheet/editor.js'):
                with pytest.raises(urllib.error.HTTPError) as error:
                    opener.open(f'http://127.0.0.1:{port}{retired}', timeout=2)
                assert error.value.code == 404
            assert (home/'history.sqlite').is_file()
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
