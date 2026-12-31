"""The budget files stay out of a drone's reach wherever the store is, and a
rehearsal cannot reach a provider beyond this machine."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness import preferences, provider as P, sandbox as S  # noqa: E402
from harness import drone as D  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
PLAN = [{"name": "Wave 1", "tasks": [{"title": "g1", "role": "gatherer", "prompt": "x"}]},
        {"name": "Audit", "tasks": [{"title": "a1", "role": "auditor", "prompt": "x"}]}]
BACKENDS = [b for b in ("bwrap", "unshare") if S.system_tool(b)]


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for var in ("UNIMATRIX_BASE_URL", "UNIMATRIX_MODEL", "UNIMATRIX_API_KEY", "UNIMATRIX_OFFLINE", "OPENCODE_API_KEY",
                "BORG_DRONE_CMD", "BORG_SWARM_DIR", "BORG_DRONE", "UNIMATRIX_DRONE_EXECUTOR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("UNIMATRIX_HOME", str(tmp_path / "uhome"))


def layouts(tmp):
    ws = tmp / "ws"
    ws.mkdir()
    (tmp / "real" / "swarms").mkdir(parents=True)
    (ws / "link").symlink_to(tmp / "real")
    (ws / "direct").symlink_to(tmp / "real" / "swarms")
    refused = [ws, ws / "swarms", ws / "link" / "swarms", ws / "direct"]
    allowed = [ws / "index" / "swarms", ws / "x" / "index" / "swarms", tmp / "swarms", tmp / "real" / "swarms"]
    return ws, refused, allowed


def test_a_store_beside_the_workspace_root_is_refused_everywhere(tmp_path):
    ws, refused, allowed = layouts(tmp_path)
    for store in refused:
        assert S.store_refusal(ws, store) and B._store_exposed(store, str(ws)), store
        code, out = B.queen_deploy(store, "g", cwd=str(ws), plan={"waves": PLAN})
        assert code == 2 and "mission store" in out["reason"]
    for store in allowed:
        assert not S.store_refusal(ws, store) and not B._store_exposed(store, str(ws)), store


def test_a_workspace_reached_through_a_link_is_the_same_workspace(tmp_path):
    ws, _, _ = layouts(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(ws)
    assert S.store_refusal(alias, ws / "swarms") and B._store_exposed(ws / "swarms", str(alias))
    assert S.store_refusal(ws, alias / "swarms") and B._store_exposed(alias / "swarms", str(ws))


def test_an_existing_mission_with_an_exposed_store_does_not_run(tmp_path):
    store = tmp_path / "root" / "index" / "swarms"
    code, out = B.queen_deploy(store, "g", cwd=str(tmp_path / "work"), plan={"waves": PLAN})
    assert code == 0
    sw = json.loads((store / f"{out['id']}.json").read_text())
    sw["cwd"] = str(store.parent)
    refusal = B._queen_refusal(sw, "gatherer", store)
    assert "mission store" in json.dumps(refusal)


def test_the_drone_and_the_sandbox_cli_refuse_an_exposed_store(tmp_path, monkeypatch, capsys):
    ws, refused, _ = layouts(tmp_path)
    monkeypatch.setenv("BORG_SWARM_DIR", str(ws / "swarms"))
    assert S.run_contained("echo '{}' > budget-grants.jsonl", ws) == 126
    assert "mission store" in capsys.readouterr().err and not (ws / "budget-grants.jsonl").exists()
    monkeypatch.setattr(D, "select_provider", lambda *a, **k: pytest.fail("the drone started"))
    for store in refused:
        out = tmp_path / "result.json"
        assert D.run_drone("x", "builder", ws, store=store, result_path=str(out), root=tmp_path) == D.EXIT_CONFIG
        assert "mission store" in out.read_text()


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("where", ["index", "x/index", "x/y/index"])
def test_a_hidden_store_cannot_be_moved_away_and_replanted(tmp_path, monkeypatch, backend, where):
    if S.available_backend() is None:
        pytest.skip("no sandbox backend on this host")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ws = tmp_path / "ws"
    index = ws / where
    (index / "swarms").mkdir(parents=True)
    top = where.split("/")[0]
    argv, env = S.build(backend, f"echo ok > made; mv {top} moved; rm -rf {top}; mkdir -p {where}; "
                                 f"echo planted > {where}/budget-grants.jsonl; "
                                 f"echo planted > {where}/borg-settings.json; true", ws, [index])
    subprocess.run(argv, env=env, cwd=ws, capture_output=True, timeout=60)
    assert (ws / "made").exists()  # the sandbox did run
    assert not (index / "budget-grants.jsonl").exists() and not (index / "borg-settings.json").exists()
    assert (index / "swarms").is_dir()


# --- rehearsal -------------------------------------------------------------

def live_settings(monkeypatch):
    """Saved providers and roles as on a configured machine, and a transport that records."""
    monkeypatch.setattr(preferences, "load", lambda *a, **k: pytest.fail("saved providers were read"))
    monkeypatch.setattr(preferences, "_keyring", lambda *a, **k: pytest.fail("the keyring was read"))
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/lab")


def test_a_loopback_base_url_wins_over_a_role_binding(monkeypatch):
    live_settings(monkeypatch)
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("UNIMATRIX_API_KEY", "sk-lab-0000")
    prov, _ = preferences.resolve(binding={"provider": "opencode", "model": "live-model"})
    assert prov.base_url.startswith("http://127.0.0.1:9")


def test_offline_without_a_local_provider_is_refused(monkeypatch):
    live_settings(monkeypatch)
    monkeypatch.setenv("UNIMATRIX_OFFLINE", "1")
    for url in (None, "https://live.example/v1", "http://127.0.0.1.live.example/v1", "http://127.0.0.1@live.example/v1"):
        if url:
            monkeypatch.setenv("UNIMATRIX_BASE_URL", url)
        monkeypatch.setenv("UNIMATRIX_API_KEY", "sk-lab-0000")
        with pytest.raises(P.ProviderConfigError, match="Offline|only allowed for loopback|userinfo"):
            preferences.resolve(binding={"provider": "opencode", "model": "live-model"})
    with pytest.raises(P.ProviderConfigError, match="Offline"):
        preferences.credential("opencode", {"auth": "ident", "url": "https://live.example/v1"})


def test_nothing_is_sent_beyond_this_machine_offline(monkeypatch):
    monkeypatch.setenv("UNIMATRIX_OFFLINE", "1")
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: pytest.fail("a connection was made"))
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: pytest.fail("a name was looked up"))
    live = P.Provider(model="m", base_url="https://live.example/v1", api_key="k")
    with pytest.raises(P.ProviderError, match="offline"):
        live.complete([{"role": "user", "content": "x"}])
    with pytest.raises(Exception, match="offline"):
        P.open_url(__import__("urllib.request").request.Request("https://live.example/v1/models"), 1)


def test_local_calls_skip_proxies_offline(monkeypatch):
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("http_proxy", "http://192.0.2.1:1")
        monkeypatch.setenv("UNIMATRIX_OFFLINE", "1")
        monkeypatch.delenv("no_proxy", raising=False)
        import urllib.request
        with P.open_url(urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/v1/x"), 5) as r:
            assert r.read() == b"{}"
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == ["/v1/x"]


def test_a_rehearsal_stays_one_when_resumed_elsewhere(tmp_path, monkeypatch):
    store = tmp_path / "root" / "index" / "swarms"
    code, out = B.queen_deploy(store, "g", cwd=str(tmp_path / "work"), plan={"waves": PLAN}, rehearsal=True)
    sw = json.loads((store / f"{out['id']}.json").read_text())
    assert code == 0 and sw["rehearsal"] is True
    seen = {}
    monkeypatch.setattr(B.subprocess, "Popen", lambda *a, **k: seen.update(k))
    monkeypatch.setenv("BORG_DRONE_CMD", "true")
    B._queen_run_subprocess(sw, sw["waves"][0]["tasks"][0], "p", store=store)
    assert seen["env"]["UNIMATRIX_OFFLINE"] == "1"


def test_a_local_base_url_makes_the_mission_a_rehearsal_and_omp_is_refused(tmp_path, monkeypatch):
    store = tmp_path / "root" / "index" / "swarms"
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://localhost:9/v1")
    _, out = B.queen_deploy(store, "g", cwd=str(tmp_path / "work"), plan={"waves": PLAN}, executor="omp")
    sw = json.loads((store / f"{out['id']}.json").read_text())
    monkeypatch.delenv("UNIMATRIX_BASE_URL")
    assert sw["rehearsal"] is True
    assert "OMP" in json.dumps(B._queen_refusal(sw, "gatherer", store))


@pytest.mark.parametrize("first", [False, True])
def test_live_missions_and_rehearsals_are_not_reused_for_each_other(tmp_path, first):
    store = tmp_path / "root" / "index" / "swarms"
    a = dict(cwd=str(tmp_path / "work"), plan={"waves": PLAN})
    assert B.queen_deploy(store, "g", rehearsal=first, **a)[0] == 0
    code, out = B.queen_deploy(store, "g", rehearsal=not first, **a)
    assert code == 2 and "rehearsal" in out["reason"]
