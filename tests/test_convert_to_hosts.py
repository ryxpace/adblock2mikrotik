import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest
import requests

import convert_to_hosts

# ---------------------------------------------------------------------------
# fetch_rules
# ---------------------------------------------------------------------------


@patch("convert_to_hosts.requests.Session")
def test_fetch_rules_success(mock_session_cls: MagicMock) -> None:
    """Test successful fetch of rules from URL on first attempt."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.iter_lines.return_value = [
        "||example.com^",
        "# comment",
        "  ",
        "||test.com^",
    ]
    mock_response.raise_for_status = MagicMock()

    mock_session = MagicMock()
    mock_session.get.return_value.__enter__.return_value = mock_response
    mock_session_cls.return_value.__enter__.return_value = mock_session

    result, elapsed = convert_to_hosts.fetch_rules("http://fakeurl")
    assert result == ["||example.com^", "||test.com^"]
    assert isinstance(elapsed, float)


@patch("convert_to_hosts.time.sleep")
@patch("convert_to_hosts.requests.Session")
def test_fetch_rules_retries_then_fails(
    mock_session_cls: MagicMock,
    mock_sleep: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test fetch retry logic: 3 attempts with exponential backoff, then failure."""
    mock_session = MagicMock()
    mock_session.get.side_effect = requests.RequestException("Network error")
    mock_session_cls.return_value.__enter__.return_value = mock_session

    result, elapsed = convert_to_hosts.fetch_rules("http://fakeurl")

    assert result == []
    assert mock_session.get.call_count == 3
    assert mock_sleep.call_count == 2
    mock_sleep.assert_any_call(2)
    mock_sleep.assert_any_call(4)

    captured = capsys.readouterr()
    assert "Error fetching http://fakeurl after 3 attempts" in captured.out


# ---------------------------------------------------------------------------
# load_config
# ---------------------------------------------------------------------------


@pytest.fixture
def default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point convert_to_hosts._DEFAULT_CONFIG_FILE at a controlled temp file,
    so fallback tests don't depend on the real config.toml.example content.
    """
    default_file = tmp_path / "config.toml.example"
    default_file.write_text(
        '[sources]\nurls = ["https://default.example/a.txt", "https://default.example/b.txt"]\n'
    )
    monkeypatch.setattr(convert_to_hosts, "_DEFAULT_CONFIG_FILE", default_file)
    return default_file


DEFAULT_URLS = ["https://default.example/a.txt", "https://default.example/b.txt"]


def test_load_config_file_not_found(
    default_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Falls back to config.toml.example when config.toml does not exist."""
    result = convert_to_hosts.load_config("nonexistent_config.toml")

    assert result == DEFAULT_URLS
    captured = capsys.readouterr()
    assert "not found" in captured.out
    assert str(default_config) in captured.out
    assert "2 sources" in captured.out


def test_main_requires_explicit_config_path_in_strict_mode(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Strict mode aborts before config lookup, fetch, or write without an argument."""
    monkeypatch.setenv("REQUIRE_CONFIG_PATH", "1")

    with (
        patch("sys.argv", ["convert_to_hosts.py"]),
        patch("convert_to_hosts.load_config") as mock_load_config,
        patch("convert_to_hosts.fetch_rules") as mock_fetch_rules,
        patch("convert_to_hosts.os.fdopen", new_callable=mock_open) as mock_file,
    ):
        with pytest.raises(SystemExit) as excinfo:
            convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_load_config.assert_not_called()
    mock_fetch_rules.assert_not_called()
    mock_file.assert_not_called()
    assert "explicit config path" in capsys.readouterr().err


def test_main_rejects_blank_config_path_in_strict_mode(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Strict mode rejects an empty argument before config lookup or fetch."""
    monkeypatch.setenv("REQUIRE_CONFIG_PATH", "1")

    with (
        patch("sys.argv", ["convert_to_hosts.py", ""]),
        patch("convert_to_hosts.load_config") as mock_load_config,
        patch("convert_to_hosts.fetch_rules") as mock_fetch_rules,
        patch("convert_to_hosts.os.fdopen", new_callable=mock_open) as mock_file,
    ):
        with pytest.raises(SystemExit) as excinfo:
            convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_load_config.assert_not_called()
    mock_fetch_rules.assert_not_called()
    mock_file.assert_not_called()
    assert "explicit config path" in capsys.readouterr().err


@patch("convert_to_hosts.os.fchmod")
@patch("convert_to_hosts.tempfile.mkstemp", return_value=(123, "stub.tmp"))
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("pathlib.Path.replace")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_strict_mode_with_explicit_path_writes_output(
    mock_file: MagicMock,
    mock_replace: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    mock_mkstemp: MagicMock,
    mock_fchmod: MagicMock,
) -> None:
    """Strict mode still runs when CI passes an explicit config path."""
    mock_load_config.return_value = ["https://example.com/list.txt"]
    mock_fetch_rules.return_value = (["||ads.example.com^"], 0.1)

    with (
        patch.dict(os.environ, {"REQUIRE_CONFIG_PATH": "1"}),
        patch("sys.argv", ["convert_to_hosts.py", "config.toml"]),
    ):
        convert_to_hosts.main()

    mock_load_config.assert_called_once_with("config.toml")
    mock_fetch_rules.assert_called_once_with("https://example.com/list.txt")
    assert mock_file.call_count == 1
    mock_replace.assert_called_once_with(convert_to_hosts._get_output_file())
    written_text = "".join(call.args[0] for call in mock_file().write.call_args_list)
    assert "0.0.0.0 ads.example.com" in written_text


@patch("convert_to_hosts.os.fchmod")
@patch("convert_to_hosts.tempfile.mkstemp", return_value=(123, "stub.tmp"))
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("pathlib.Path.replace")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_publishes_all_domains_from_one_hosts_line(
    mock_file: MagicMock,
    mock_replace: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    mock_mkstemp: MagicMock,
    mock_fchmod: MagicMock,
) -> None:
    """One hosts line with two domains must publish both domains."""
    mock_load_config.return_value = ["https://example.com/hosts.txt"]
    mock_fetch_rules.return_value = (
        ["0.0.0.0 a.example.com b.example.com"],
        0.1,
    )

    convert_to_hosts.main()

    written_text = "".join(call.args[0] for call in mock_file().write.call_args_list)
    assert "0.0.0.0 a.example.com" in written_text
    assert "0.0.0.0 b.example.com" in written_text


def test_load_config_reads_urls(tmp_path: Path) -> None:
    """Reads URL list from a valid config.toml (no fallback needed)."""
    config = tmp_path / "config.toml"
    config.write_text(
        '[sources]\nurls = ["https://example.com/list1.txt", "https://example.com/list2.txt"]\n'
    )

    result = convert_to_hosts.load_config(config)

    assert result == ["https://example.com/list1.txt", "https://example.com/list2.txt"]


def test_load_config_missing_urls_key_is_an_error(
    default_config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A present config.toml without a usable [sources] urls is a config error:
    it must NOT be silently replaced by the bundled defaults."""
    config = tmp_path / "config.toml"
    config.write_text("[sources]\n# no urls key\n")

    result = convert_to_hosts.load_config(config)

    assert result == []
    assert "no usable" in capsys.readouterr().out


def test_load_config_invalid_toml_is_an_error(
    default_config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Malformed TOML is a config error, not a reason to use the defaults."""
    config = tmp_path / "config.toml"
    config.write_text("this is not valid toml ][[\n")

    result = convert_to_hosts.load_config(config)

    assert result == []
    assert "no usable" in capsys.readouterr().out


@pytest.mark.parametrize(
    "content",
    [
        '[sources]\nurls = "https://example.com/list.txt"\n',  # string, not a list
        "[sources]\nurls = [1, 2]\n",  # list of non-strings
        "[sources]\nurls = []\n",  # empty list -> nothing to do
        'sources = "not a table"\n',  # [sources] is not a table at all
    ],
    ids=[
        "urls_is_string",
        "urls_has_non_strings",
        "urls_is_empty",
        "sources_is_not_a_table",
    ],
)
def test_load_config_rejects_malformed_sources(
    default_config: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
) -> None:
    """Structurally wrong [sources] must be rejected, not taken at face value.

    Regression: a bare string (``urls = "https://…"``) used to be returned as-is
    and then iterated character by character, so main() would "fetch" from
    "h", "t", "t"… and silently produce a bogus file.
    """
    config = tmp_path / "config.toml"
    config.write_text(content)

    assert convert_to_hosts.load_config(config) == []
    assert "no usable" in capsys.readouterr().out


def test_load_config_deduplicates_urls_preserving_order(
    default_config: Path, tmp_path: Path
) -> None:
    """Duplicate source URLs collapse to a single entry (config order kept).

    Regression: main() keys fetched results by URL and deletes each key as it
    converts, so a URL listed twice raised KeyError mid-conversion.
    """
    config = tmp_path / "config.toml"
    config.write_text(
        "[sources]\n"
        'urls = ["https://example.com/a.txt", "https://example.com/b.txt", '
        '"https://example.com/a.txt"]\n'
    )

    assert convert_to_hosts.load_config(config) == [
        "https://example.com/a.txt",
        "https://example.com/b.txt",
    ]


@pytest.mark.parametrize(
    "make_default_file",
    [
        lambda p: None,  # default file simply doesn't exist
        lambda p: p.write_text("[sources]\n# no urls key here either\n"),
    ],
    ids=["default_file_missing", "default_file_has_no_urls"],
)
def test_load_config_returns_empty_when_fallback_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make_default_file: Callable[[Path], object],
) -> None:
    """If config.toml is missing AND the bundled config.toml.example is itself
    missing or unusable, load_config must degrade to an empty list (not raise)
    so main() can report a clear error instead of crashing.
    """
    default_file = tmp_path / "config.toml.example"
    make_default_file(default_file)
    monkeypatch.setattr(convert_to_hosts, "_DEFAULT_CONFIG_FILE", default_file)

    result = convert_to_hosts.load_config(tmp_path / "nonexistent_config.toml")

    assert result == []
    captured = capsys.readouterr()
    assert "Error" in captured.out


# ---------------------------------------------------------------------------
# _get_output_file
# ---------------------------------------------------------------------------


def test_get_output_file_default() -> None:
    """Returns 'hosts.txt' in CWD when OUTPUT_DIR is not set."""
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("OUTPUT_DIR", None)
        assert convert_to_hosts._get_output_file() == Path("hosts.txt")


def test_get_output_file_with_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Returns path inside OUTPUT_DIR when env var is set."""
    monkeypatch.setenv("OUTPUT_DIR", "/output")
    assert convert_to_hosts._get_output_file() == Path("/output/hosts.txt")


def test_source_name() -> None:
    """source_name returns the last path segment of a URL used in logs/header."""
    assert convert_to_hosts._source_name("https://example.com/list1.txt") == "list1.txt"
    assert (
        convert_to_hosts._source_name("https://example.com/a/b/list2.txt")
        == "list2.txt"
    )
    assert convert_to_hosts._source_name("https://example.com/") == ""


# ---------------------------------------------------------------------------
# main / write_output
# ---------------------------------------------------------------------------


@patch("convert_to_hosts.os.fchmod")
@patch("convert_to_hosts.tempfile.mkstemp", return_value=(123, "stub.tmp"))
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("pathlib.Path.replace")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main(
    mock_file: MagicMock,
    mock_replace: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    mock_mkstemp: MagicMock,
    mock_fchmod: MagicMock,
) -> None:
    """Test main orchestration: fetch, convert, deduplicate, and write to file."""
    mock_load_config.return_value = DEFAULT_URLS
    mock_fetch_rules.return_value = (
        [
            "||example.com^",
            "||example.com^",  # duplicate
            "||test.com^$third-party",
            "# comment",
            "",
        ],
        0.5,
    )

    convert_to_hosts.main()

    # Verify that the private staging file was opened for writing once
    assert mock_file.call_count == 1

    # Verify the temp file was atomically moved into place over the real output file
    mock_replace.assert_called_once_with(convert_to_hosts._get_output_file())

    # fetch_rules must be called once per source URL
    assert mock_fetch_rules.call_count == len(DEFAULT_URLS)

    handle = mock_file()
    written_text = "".join(call.args[0] for call in handle.write.call_args_list)

    assert "Title:" in written_text
    assert "0.0.0.0 example.com" in written_text
    assert written_text.count("0.0.0.0 example.com") == 1  # deduplicated globally
    assert "0.0.0.0 test.com" in written_text
    assert "# Converted 2 rules from this source" in written_text
    # First source converts 2 rules; all subsequent sources return duplicates -> 0 unique each
    assert (
        written_text.count("# Converted 0 rules from this source")
        == len(DEFAULT_URLS) - 1
    )


@patch("convert_to_hosts.os.fchmod")
@patch("convert_to_hosts.tempfile.mkstemp", return_value=(123, "stub.tmp"))
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("pathlib.Path.replace")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_distinct_unique_domains_per_source(
    mock_file: MagicMock,
    mock_replace: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    mock_mkstemp: MagicMock,
    mock_fchmod: MagicMock,
) -> None:
    """Each source can contribute genuinely different unique domains — not just
    "first source has everything, the rest are 0", as in test_main.

    Also verifies that a domain repeated *across different* sources (not just
    duplicated within one source) is still deduplicated globally and counted
    only once, attributed to whichever source is processed first (config order).
    """
    mock_load_config.return_value = DEFAULT_URLS
    url_a, url_b = DEFAULT_URLS

    rules_by_url = {
        url_a: ["||alpha.com^", "||shared.com^"],
        url_b: ["||beta.com^", "||shared.com^"],  # shared.com repeats across sources
    }
    mock_fetch_rules.side_effect = lambda url: (rules_by_url[url], 0.1)

    convert_to_hosts.main()

    handle = mock_file()
    written_text = "".join(call.args[0] for call in handle.write.call_args_list)

    # Each source's own unique domain is present
    assert "0.0.0.0 alpha.com" in written_text
    assert "0.0.0.0 beta.com" in written_text

    # shared.com appears in both sources but must be written only once overall
    assert written_text.count("0.0.0.0 shared.com") == 1
    assert "Total unique domains: 3" in written_text

    # First source (url_a): alpha.com + shared.com = 2 new domains.
    # Second source (url_b): beta.com is new, shared.com was already seen = 1 new domain.
    assert "# Converted 2 rules from this source" in written_text
    assert "# Converted 1 rules from this source" in written_text


@pytest.mark.parametrize(
    "fetch_result",
    [
        ([], 0.5),  # fetch_rules returns [] once its retries are exhausted
        RuntimeError("boom"),  # unexpected exception raised by the worker
    ],
    ids=["empty_result", "raised_exception"],
)
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_unfetchable_source_fails_the_run(
    mock_file: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    capsys: pytest.CaptureFixture[str],
    fetch_result: tuple[list[str], float] | Exception,
) -> None:
    """A source that yields nothing must fail the run with a non-zero status —
    never a KeyError from the conversion loop, never a silent success."""
    mock_load_config.return_value = ["https://example.com/list.txt"]
    if isinstance(fetch_result, Exception):
        mock_fetch_rules.side_effect = fetch_result
    else:
        mock_fetch_rules.return_value = fetch_result

    with pytest.raises(SystemExit) as excinfo:
        convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_file.assert_not_called()
    assert "failed to fetch" in capsys.readouterr().out


@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_partial_source_failure_exits_nonzero(
    mock_file: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """If one of several sources is unavailable, publishing the smaller list
    would silently narrow the blocklist for every subscriber, so the run must
    fail and leave the previous hosts.txt in place."""
    url_ok = "https://example.com/ok.txt"
    url_bad = "https://example.com/bad.txt"
    mock_load_config.return_value = [url_ok, url_bad]
    mock_fetch_rules.side_effect = lambda url: (
        (["||ads.example.com^"], 0.1) if url == url_ok else ([], 0.1)
    )

    with pytest.raises(SystemExit) as excinfo:
        convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_file.assert_not_called()
    captured = capsys.readouterr()
    assert "1 of 2 source(s) failed to fetch" in captured.out
    assert url_bad in captured.out


@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_source_with_no_valid_domains_fails_the_run(
    mock_file: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A source that answers with lines but no supported rules must fail the run.

    Otherwise the other sources publish a narrower list and CI stays green.
    """
    bad_url = "https://example.com/challenge.txt"
    good_url = "https://example.com/good.txt"
    mock_load_config.return_value = [bad_url, good_url]
    mock_fetch_rules.side_effect = lambda url: (
        (["<html>Access denied</html>", "Please enable JavaScript"], 0.1)
        if url == bad_url
        else (["||good.example^"], 0.1)
    )

    with pytest.raises(SystemExit) as excinfo:
        convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_file.assert_not_called()
    captured = capsys.readouterr().out
    assert bad_url in captured
    assert "no valid domains" in captured


@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.load_config")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_no_valid_rules_exits_nonzero(
    mock_file: MagicMock,
    mock_load_config: MagicMock,
    mock_fetch_rules: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every source answered, but none contained a supported ||domain^ rule:
    the run must fail instead of exiting 0 with a stale hosts.txt in place."""
    mock_load_config.return_value = ["https://example.com/list.txt"]
    mock_fetch_rules.return_value = (
        [
            "# comment only",
            "",
            "invalid_rule_without_pipes",
            "|single_pipe^",
        ],
        0.5,
    )

    with pytest.raises(SystemExit) as excinfo:
        convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_file.assert_not_called()
    assert "no valid domains" in capsys.readouterr().out


@patch("convert_to_hosts.load_config")
@patch("convert_to_hosts.fetch_rules")
@patch("convert_to_hosts.os.fdopen", new_callable=mock_open)
def test_main_no_sources_exits_before_conversion(
    mock_file: MagicMock,
    mock_fetch_rules: MagicMock,
    mock_load_config: MagicMock,
) -> None:
    """Regression test: an unusable source list must abort with a non-zero exit
    status *before* the thread pool is built — ThreadPoolExecutor(max_workers=0)
    raises ValueError otherwise, and a silent exit-0 would leave CI green while
    nothing is ever regenerated.
    """
    mock_load_config.return_value = []

    with pytest.raises(SystemExit) as excinfo:
        convert_to_hosts.main()

    assert excinfo.value.code == 1
    mock_fetch_rules.assert_not_called()
    mock_file.assert_not_called()


# Parameterized tests for extract_domains validation
@pytest.mark.parametrize(
    "rule, expected",
    [
        ("||example.com^", ["example.com"]),
        ("||example.com^$third-party", ["example.com"]),
        ("||example.com^  # comment", ["example.com"]),
        ("||Sub.DomAIN.ExAmPlE.cOm^", ["sub.domain.example.com"]),
        ("0.0.0.0 example.com", ["example.com"]),
        ("0.0.0.0 a.example.com b.example.com", ["a.example.com", "b.example.com"]),
        (
            "0.0.0.0 good.example.com bad_host also.example.com",
            ["good.example.com", "also.example.com"],
        ),
        ("example.com", ["example.com"]),
    ],
)
def test_extract_domains_valid(rule: str, expected: list[str]) -> None:
    """Test extraction of valid domains from documented input formats."""
    assert convert_to_hosts.extract_domains(rule) == expected


@pytest.mark.parametrize(
    "rule",
    [
        "",
        "# some comment",
        "|example.com^",
        "||invalid_domain^",
        "||example..com^",
        "||.example.com^",
        "||example.com.^",
    ],
)
def test_extract_domains_invalid(rule: str) -> None:
    """Test that invalid/unsupported Adblock rules return no domains."""
    assert convert_to_hosts.extract_domains(rule) == []


def test_write_output_direct(tmp_path: Path) -> None:
    """Direct unit test for write_output — verifies structure without going through main()."""
    output_file = tmp_path / "hosts.txt"
    url = "https://example.com/list.txt"
    source_data = {url: ["example.com", "test.com"]}

    convert_to_hosts.write_output(output_file, source_data, 2)

    content = output_file.read_text()

    # check Header
    assert "Title:" in content
    assert "Last modified:" in content
    assert "# - https://example.com/list.txt" in content

    # check that the 0.0.0.0 prefix is successfully inserted during file writing
    assert f"# Source: {url}" in content
    assert "0.0.0.0 example.com" in content
    assert "0.0.0.0 test.com" in content
    assert "# Converted 2 rules from this source" in content

    # Footer
    assert content.strip().endswith("Total unique domains: 2")


def test_write_output_no_leftover_temp_file(tmp_path: Path) -> None:
    """After a successful write, the hidden .tmp file must not remain on disk."""
    output_file = tmp_path / "hosts.txt"
    source_data = {"https://example.com/list.txt": ["example.com"]}

    convert_to_hosts.write_output(output_file, source_data, 1)

    assert output_file.exists()
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_output_is_world_readable(tmp_path: Path) -> None:
    """Published hosts.txt keeps a mode readable by other local users."""
    output_file = tmp_path / "hosts.txt"
    source_data = {"https://example.com/list.txt": ["example.com"]}

    convert_to_hosts.write_output(output_file, source_data, 1)

    assert output_file.stat().st_mode & 0o777 == 0o644


def test_write_output_uses_private_temp_file_per_run(tmp_path: Path) -> None:
    """Each write stages in a different temp file, so overlapping runs cannot collide."""
    output_file = tmp_path / "hosts.txt"
    source_data = {"https://example.com/list.txt": ["example.com"]}
    real_replace = Path.replace
    staged_paths: list[Path] = []

    def record_replace(self: Path, target: Path) -> Path:
        staged_paths.append(self)
        return real_replace(self, target)

    with patch.object(Path, "replace", autospec=True, side_effect=record_replace):
        convert_to_hosts.write_output(output_file, source_data, 1)
        first_content = output_file.read_text()
        convert_to_hosts.write_output(output_file, source_data, 1)
        second_content = output_file.read_text()

    assert len(staged_paths) == 2
    assert staged_paths[0] != staged_paths[1]
    assert "0.0.0.0 example.com" in first_content
    assert "0.0.0.0 example.com" in second_content


def test_write_output_preserves_existing_file_on_failure(tmp_path: Path) -> None:
    """If writing fails mid-way, the original output_file must be left untouched
    and the temporary file must be cleaned up (no partial/corrupt file visible)."""
    output_file = tmp_path / "hosts.txt"
    output_file.write_text("previous good content\n")
    source_data = {"https://example.com/list.txt": ["example.com"]}

    with patch("convert_to_hosts.os.fdopen", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            convert_to_hosts.write_output(output_file, source_data, 1)

    # Original file untouched, no leftover temp file
    assert output_file.read_text() == "previous good content\n"
    assert list(tmp_path.glob(".*.tmp")) == []
