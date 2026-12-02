"""The hygiene check's search for internal Atlassian links: what it reports, and what it does not.

The check is loaded from the action's script, so what is tested is the script that ships.  The
links it should report are assembled at run time, so that this file holds none for the check to
find.
"""

import pytest
from conftest import load_hygiene

HOST = "example" + "." + "atlassian" + ".net"


def findings(tmp_path, line):
    path = tmp_path / "notes.md"
    path.write_text(line + "\n", encoding="utf-8")
    return load_hygiene().check_no_internal_references(tmp_path, [path], [path])


@pytest.mark.parametrize("link", [
    f"https://{HOST}/wiki/spaces/XY/pages/123",
    f"https://{HOST}/browse/" + "XY" + "-22",
    f"https://{HOST}/jira/software/projects/XY/boards/1",
    # Written without its scheme, as a link pasted from an address bar often is.
    f"{HOST}/browse/" + "XY" + "-22",
    f"{HOST}/wiki/spaces/XY/pages/123",
])
def test_an_internal_link_is_reported(tmp_path, link):
    (finding,) = findings(tmp_path, f"See {link} for the decision.")
    assert finding.startswith("notes.md:1: internal Atlassian link (")


def test_a_wiki_path_with_no_host_is_reported(tmp_path):
    assert findings(tmp_path, "Moved to " + "/wiki" + "/spaces/XY") == [
        "notes.md:1: internal Atlassian link (/wiki/spaces/)"
    ]


@pytest.mark.parametrize("line", [
    # A bare tracker-key shape is not searched for: standards, licences, product codes and
    # vendors' error codes all share it.
    "Fixes " + "XY" + "-22",
    "License: GPL-3+ and Unicode-DFS-2016",
    "Tariff E-1R-AGILE-24-10-01-C, error KT-CT-1139",
    # The hostname named as text, not as a link: an instruction forbidding such links says it.
    "Never put an " + "atlassian" + ".net" + "/wiki link in a commit message",
])
def test_what_is_not_a_link_is_not_reported(tmp_path, line):
    assert findings(tmp_path, line) == []
