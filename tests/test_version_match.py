import json
import tomllib

import tg_reader


def test_version_matches_pyproject_server_json_and_module() -> None:
    with open("pyproject.toml", "rb") as fh:
        pyproject = tomllib.load(fh)
    with open("server.json", "rb") as fh:
        server = json.load(fh)
    assert tg_reader.__version__ == "1.10.1"
    assert pyproject["project"]["version"] == tg_reader.__version__
    assert server["version"] == tg_reader.__version__
    assert server["packages"][0]["version"] == tg_reader.__version__
