"""Guard the committed sensor archive redaction and record projection."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

CAPTURE_DIR = Path(__file__).resolve().parents[2] / "services/sensor-data/data"
FIELD = "token"
REDACTED = "__REDACTED__"

# The digests cover the non-credential projection and the exact redacted bytes.
CAPTURES = (
    (
        "telemetry_moisture_2025-06-06.jsonl",
        15,
        "60f5c1afd7e5d08d60b05ae7ac426e25cf3476e3fbb5026b8b7a5654b51d6192",
        "33c984d9b97b5ae4ce97a24e744679669595bb9140d3c5b03fbe5c6fcb89787c",
    ),
    (
        "telemetry_moisture_2025-06-29.jsonl",
        3,
        "8b9d3667b657d6a0327e447e09dcb2d559c0b2dcb71a51e920250d3c21aba649",
        "15c04af8a4fda7ca087a6d5679df1ce71f8520c20a5d98e48d5d1d3c49ef18e3",
    ),
    (
        "telemetry_unknown_2025-07-17.jsonl",
        1,
        "0a724ce63d1e48744705e56899748e6298acd98160815e7117f930521e40fc46",
        "6eb79f78b6b044762e1196d3ec8a27afd4cc727e3f8bbb6e536b8e4e2dd4d259",
    ),
    (
        "telemetry_unknown_2025-07-30.jsonl",
        1,
        "03eee2d3284cfb8a3eb78e46469993e77d9c1237e34edeb085df0d5e08400411",
        "242f30adc04336d0db06465214785bc69a1b02b5ac104aae61499e17b4e6fd92",
    ),
    (
        "telemetry_water-level_2025-06-06.jsonl",
        15,
        "f62b00a1d1deb3155420f439de4333a7cb3ab6d6c42aba2db21d63ee1e105423",
        "7b336fcc26a1ddd73b53aebb010f895d7010c00e111eedce025b2f2cf897dcc1",
    ),
    (
        "telemetry_water-level_2025-06-30.jsonl",
        2,
        "1549b1bc2db35cd5ae19b63b4b4a16e67390e12195f5d06795831ff89ddaa2d0",
        "eda2adb69a42fb5a62f6da0994dbffa18471f182643e509dfdeb3344d483522b",
    ),
    (
        "telemetry_water-level_2025-07-01.jsonl",
        576,
        "7685ba653cec9b366558734af54b636222bfaf41b3c4514a778b693ae2b7cbc0",
        "50c46d8a32ed1bd1071dbfb7887b5b0b3b230b470a0ea7c4324b6aaad989204e",
    ),
    (
        "telemetry_water-level_2025-07-02.jsonl",
        398,
        "c36a0551bc5282b53032b0ad2adae41454f9f5af9e7201cdb7ef4baa72e24b43",
        "3721b52c802bdb6adbf843fa0109872d6a53c6e1235658a1dc71ce7d98d1bffa",
    ),
    (
        "telemetry_water-level_2025-07-03.jsonl",
        2287,
        "afa287595086d7440e040da758806588090da4e15e78e6c271d6b3428007d6d2",
        "c8b35e585e72d5293a9b658124bb11759522fd923d3c4319d572d20d3b75bb54",
    ),
    (
        "telemetry_water-level_2025-07-04.jsonl",
        1,
        "40a08af20947b132605ba2398c1a68e0143b671ecd5c1465215728e1275a454d",
        "03327f2bd1e2513359eda0ce03d633a1e9c262eafa64391bcd273ded1f81243e",
    ),
    (
        "telemetry_water-level_2025-07-07.jsonl",
        1024,
        "695f561b089d54aa5fa96001c33c2c1fc627faf88de13b3a34ea1aad07eb2878",
        "5ca46f3c6868b901a8dfb8624ee8510c1005351846221f58c9d56dcca04ce405",
    ),
    (
        "telemetry_water-level_2025-07-08.jsonl",
        507,
        "d7f8ba5840bf11503efba331035c4ab943abc818005d37b400024f31e7c43ed2",
        "4665986982da0b3b932dd3d6781cf7be180146394d8636797c0a930317c868de",
    ),
    (
        "telemetry_water-level_2025-07-09.jsonl",
        197,
        "821926ee51ad6c5818ae0ff0ff66ff6c1d73344c71e2dcf0239cb842fdbc65ad",
        "4ebd5a84d670cea9bd35ab4b68f90d9988108c76909cea62bf4ee1b9c827a1b3",
    ),
    (
        "telemetry_water-level_2025-07-10.jsonl",
        521,
        "9ba5d4c96539007f5e33bb0b22949a8c743c2d5e4bd3ae9b22ea155c3cfa072a",
        "d6c830b0b736a26ac5153963b6aeacc8b26f370114b94cf5afcd340f04d60313",
    ),
    (
        "telemetry_water-level_2025-07-11.jsonl",
        102,
        "899b32c34ae76af89d783fa281109422d128755a99e5beedb9585665f3e7e93c",
        "a1a88fb7dd9b812be3d4b2db690656d1b61674f671ada7d19a0cd29755b0858e",
    ),
    (
        "telemetry_water-level_2025-07-12.jsonl",
        138,
        "93a2e0760cd68d0bcc60b74917c38cf84f9812e4dbb4db72c4f48940a5a6bf11",
        "98e3b5e7af3054e4ea86d8411e7f94ca8ebcf97d24079541f6932bf5663a682d",
    ),
    (
        "telemetry_water-level_2025-07-13.jsonl",
        144,
        "bc95f584d0c6cdc707a6f653a9a64bc370cdbd7e5d172329a3de60150309e74c",
        "9fd7a16af4fb69b394e9fe1d3e7cbfec135a012bb48debe9e6ad24874891f546",
    ),
    (
        "telemetry_water-level_2025-07-14.jsonl",
        198,
        "bc31914d121c13ca069a95a952ab2b12f8e3ab7cda962894fc4b5b0d112e1f29",
        "1a6d9047b17521f01fae29c9e6622f937ab05141e01e84d74a33f7284838f003",
    ),
    (
        "telemetry_water-level_2025-07-15.jsonl",
        144,
        "a70171c9b2223b6db5741f83b21453912acec7f19692a86075a1402afeba17fc",
        "4df9884514489059e70fa3ea95bcaae3197a66b96f5cb24611452069388942eb",
    ),
    (
        "telemetry_water-level_2025-07-16.jsonl",
        72,
        "ec37c9ab47288aa1ec184e55857f7fad6ed0fe97abaa8ecd653b780f8de6a21c",
        "80ee4e56a561ba216277a99a671da5a85085524ffc7dddb015480b12e2ff4140",
    ),
    (
        "telemetry_water-level_2025-07-17.jsonl",
        72,
        "efb055f185e0028d3b39d747d37401f90e2c073fa3f477454c89ab3e69743ae8",
        "903d22dffad22c39b7928071629782211becbc1edbadd9564cea48efa88b56d2",
    ),
    (
        "telemetry_water-level_2025-07-18.jsonl",
        72,
        "eb1e12ba2141456c28075a23aa571ece71c73ea3839730977be444a8b97a7c55",
        "51754b63c8ec4214330934cbecd6586967998998cb6668aa8a172bedae180361",
    ),
    (
        "telemetry_water-level_2025-07-19.jsonl",
        72,
        "cff22452ed22f51e604a47b754784f53610a693ae68d030be26e70ad65b7cd2f",
        "9f2d40abd9fc338594a2d618de597a5c69c679cc0ad9cbd40010a80dac77a487",
    ),
    (
        "telemetry_water-level_2025-07-20.jsonl",
        42,
        "9f889c36776fc7874ac96742d3b41dccc30b6e081a4051621effad18be78d60d",
        "501237d4a7c961fbfd764a4d572e193c9a7529b30906371bdb88a7167520ed4b",
    ),
    (
        "telemetry_water-level_2025-07-30.jsonl",
        343,
        "f2ffd0d9d1b05110439fc61bff2a4070664e089466f1694401a7301d57ec487b",
        "ed4f0b0000cdcdd1fd8982c841d5847a4f92a02363ab08bf85597338ff4da44c",
    ),
)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _reject_nonstandard_constant(_value: str) -> None:
    raise ValueError("Nonstandard JSON constant")


def _check_capture(
    path: Path, expected_count: int, expected_projection: str, expected_bytes: str | None = None
) -> None:
    try:
        data = path.read_bytes()
        records = data.decode("utf-8").splitlines()
    except (OSError, UnicodeError):
        pytest.fail(f"{path.name} cannot be read as UTF-8", pytrace=False)
    count = len(records)
    if count != expected_count:
        pytest.fail(f"{path.name} has {count} rows, expected {expected_count}", pytrace=False)

    projection = hashlib.sha256()
    for number, line in enumerate(records, start=1):
        try:
            record = json.loads(
                line,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_nonstandard_constant,
            )
        except (ValueError, RecursionError):
            pytest.fail(f"{path.name}:{number} is not unambiguous JSON", pytrace=False)
        if not isinstance(record, dict):
            pytest.fail(f"{path.name}:{number} is not an object", pytrace=False)
        if record.pop(FIELD, None) != REDACTED:
            pytest.fail(f"{path.name}:{number} has an unredacted or missing field", pytrace=False)
        try:
            row = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            projection.update(row.encode("utf-8"))
        except (TypeError, ValueError, RecursionError):
            pytest.fail(f"{path.name}:{number} cannot be projected safely", pytrace=False)
        projection.update(b"\n")

    if projection.hexdigest() != expected_projection:
        pytest.fail(f"{path.name} has a different non-credential projection", pytrace=False)
    if expected_bytes is not None and hashlib.sha256(data).hexdigest() != expected_bytes:
        pytest.fail(f"{path.name} has different archive bytes", pytrace=False)


@pytest.mark.parametrize(
    ("name", "expected_count", "expected_projection", "expected_bytes"), CAPTURES
)
def test_captured_telemetry_tokens_are_redacted(
    name: str, expected_count: int, expected_projection: str, expected_bytes: str
) -> None:
    _check_capture(CAPTURE_DIR / name, expected_count, expected_projection, expected_bytes)


def test_duplicate_archive_key_is_rejected(tmp_path: Path) -> None:
    canary = "synthetic-archive-value"
    field = json.dumps(FIELD)
    row = f"{{{field}:{json.dumps(canary)},{field}:{json.dumps(REDACTED)}}}"
    path = tmp_path / "synthetic.jsonl"
    path.write_text(row + "\n", encoding="utf-8")
    projection = hashlib.sha256(b"{}\n").hexdigest()

    with pytest.raises(pytest.fail.Exception, match="not unambiguous JSON") as failure:
        _check_capture(path, 1, projection)
    assert canary not in str(failure.value)


def test_archive_row_count_failure_is_private(tmp_path: Path) -> None:
    canary = "synthetic-archive-metadata"
    path = tmp_path / "synthetic.jsonl"
    path.write_text(json.dumps({"metadata": canary}) + "\n", encoding="utf-8")

    with pytest.raises(pytest.fail.Exception, match="1 rows, expected 2") as failure:
        _check_capture(path, 2, "")
    assert canary not in str(failure.value)

def test_archive_guard_rejects_byte_only_changes(tmp_path: Path) -> None:
    path = tmp_path / "synthetic.jsonl"
    pristine = json.dumps({FIELD: REDACTED}, separators=(",", ":")).encode() + b"\n"
    path.write_bytes(pristine.replace(b"\n", b"\r\n"))
    projection = hashlib.sha256(b"{}\n").hexdigest()

    with pytest.raises(pytest.fail.Exception, match="has different archive bytes"):
        _check_capture(path, 1, projection, hashlib.sha256(pristine).hexdigest())
