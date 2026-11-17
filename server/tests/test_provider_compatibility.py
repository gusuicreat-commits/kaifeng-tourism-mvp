import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from bianliang.config import Settings
from bianliang.providers.coordinates import gcj02_point, wgs84_to_gcj02
from bianliang.providers.live_check import print_result, run_checks
from tests.planning_helpers import DAY
from tests.provider_helpers import SECRET, fake_cli, hotels_payload, invoke, settings
from tests.test_providers import providers  # noqa: F401


@pytest.mark.parametrize("system", ["GCJ02", " GcJ02 ", "WGS84", "\tWgS84\n"])
def test_coordinates_accept_legacy_case_and_whitespace(system):
    expected = wgs84_to_gcj02(116.404, 39.915) if system.strip().lower() == "wgs84" else (116.404, 39.915)
    assert gcj02_point(116.404, 39.915, system) == pytest.approx(expected)


@pytest.mark.parametrize("system", ["UNKNOWN", "BD09", "local_demo", "", None, 42])
def test_unsupported_coordinate_systems_remain_unavailable(system):
    assert gcj02_point(116.404, 39.915, system) is None


@pytest.mark.parametrize("host", ["https://weather.example.test", "https://weather.example.test/",
                                 " HTTPS://WEATHER.EXAMPLE.TEST/ "])
def test_weather_https_host_from_environment_is_normalized(providers, monkeypatch, host):
    monkeypatch.setenv("QWEATHER_API_HOST", host)
    config = Settings(qweather_api_key=SECRET, qweather_enabled=True)
    assert config.qweather_api_host == "weather.example.test"
    result = invoke(providers(config=config), "weather")
    assert result.status == "ok" and result.params["api_host"] == "weather.example.test"
    request = providers.calls[0]
    assert str(request.url).startswith("https://weather.example.test/v7/weather/7d?")


@pytest.mark.parametrize("host", ["http://weather.example.test", "https://weather.example.test/v7",
    "https://weather.example.test:443", "https://user@weather.example.test/",
    "https://weather.example.test/v7/", "https://weather.example.test/?key=value",
    "https://weather.example.test/#fragment"])
def test_weather_rejects_hosts_with_http_path_port_or_userinfo(providers, host):
    result = invoke(providers(config=settings(qweather_api_host=host)), "weather")
    assert result.status == "not_configured" and not providers.calls


def test_flyai_relative_cli_is_resolved_from_repository_root(providers, tmp_path, monkeypatch):
    root = tmp_path / "repository"
    cli_dir = root / ".runtime/flyai"
    cli_dir.mkdir(parents=True)
    path = fake_cli(cli_dir)
    server_dir = root / "server"
    server_dir.mkdir()
    monkeypatch.setattr("bianliang.providers.flyai.REPO_ROOT", root)
    monkeypatch.setattr("bianliang.providers.flyai.shutil.which", lambda _: "/test/node")
    monkeypatch.chdir(server_dir)
    service = providers(config=settings(path.relative_to(root)))
    calls = []

    def runner(args, **kwargs):
        calls.append(args)
        assert Path(args[1]).is_file()
        return subprocess.CompletedProcess(args, 0, json.dumps(hotels_payload()).encode())

    service.flyai.runner = runner
    assert invoke(service, "hotels").status == "ok"
    assert len(calls) == 1 and calls[0][1] == str(path)


def test_flyai_absolute_cli_path_preserves_symlink(providers, tmp_path, monkeypatch):
    path = tmp_path / "linked-cli.cjs"
    path.symlink_to(fake_cli(tmp_path))
    monkeypatch.setattr("bianliang.providers.flyai.shutil.which", lambda _: "/test/node")
    service = providers(config=settings(path))

    def runner(args, **kwargs):
        assert args[1] == str(path)
        return subprocess.CompletedProcess(args, 0, json.dumps(hotels_payload()).encode())

    service.flyai.runner = runner
    assert invoke(service, "hotels").status == "ok"


def test_flyai_missing_node_is_not_configured(providers, tmp_path, monkeypatch):
    monkeypatch.setattr("bianliang.providers.flyai.shutil.which", lambda _: None)
    service = providers(config=settings(fake_cli(tmp_path)))

    def runner(*args, **kwargs):
        pytest.fail("CLI must not run without node")

    service.flyai.runner = runner
    assert invoke(service, "hotels").status == "not_configured"


@pytest.mark.parametrize("error,data_reason,expected", [
    (SimpleNamespace(code="timeout"), "missing_forecast", "timeout"),
    (None, "missing_forecast", "missing_forecast"), (None, None, "-"),
])
def test_live_check_appends_error_code_or_data_reason(capsys, error, data_reason, expected):
    result = SimpleNamespace(provider="qweather", capability="weather_daily", status="ok", from_cache=False,
        error=error, data={"temp_min": "6", "temp_max": "16", "reason": data_reason})
    print_result(result)
    assert capsys.readouterr().out.split()[-1] == expected


def test_live_check_reports_coordinate_gaps_and_disabled_providers(providers, capsys):
    run_checks(providers(), None, None, today=DAY, skip_hotels=True)
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in lines] == [
        "coordinate_unavailable", "coordinate_unavailable", "-", "coordinate_unavailable"]
    assert len(providers.calls) == 1
    config = settings(amap_web_service_key="", qweather_api_key="", flyai_api_key="")
    run_checks(providers(config=config), None, None, today=DAY)
    assert all(line.split()[-1] == "not_configured" for line in capsys.readouterr().out.splitlines())
