"""Unit tests for reconstructed AI JSON and coding response parsers."""

from smartsolver.ai.parsers import (
    clean_code_block,
    parse_ai_coding_response,
    parse_ai_json,
)


def test_parse_ai_json_direct_and_fenced():
    raw = '```json\n{"type": "mcq", "selected_option_ids": [2], "selected_option_texts": ["Paris"]}\n```'
    parsed = parse_ai_json(raw)
    assert parsed is not None
    assert parsed["type"] == "mcq"
    assert parsed["selected_option_ids"] == [2]
    assert parsed["selected_option_texts"] == ["Paris"]


def test_parse_ai_json_embedded_braces_and_regex_fallback():
    embedded = 'Here is the answer:\n{"type": "fill", "fill_values": ["42"]}\nDone.'
    assert parse_ai_json(embedded) == {"type": "fill", "fill_values": ["42"]}

    malformed = '"type": "mcq", "selected_option_ids": [0, 3], "selected_option_texts": ["Opt A"]'
    fallback = parse_ai_json(malformed)
    assert fallback is not None
    assert fallback["type"] == "mcq"
    assert fallback["selected_option_ids"] == [0, 3]
    assert fallback["selected_option_texts"] == ["Opt A"]

    assert parse_ai_json("") is None
    assert parse_ai_json("No JSON fields here") is None


def test_clean_code_block():
    assert clean_code_block("```python\nprint(1)\n```") == "print(1)"
    assert clean_code_block("") == ""


def test_parse_ai_coding_response_tags_json_and_fences():
    tagged = (
        "<HTML_CODE><h1>Hi</h1></HTML_CODE>\n"
        "<CSS_CODE>h1 { color: green; }</CSS_CODE>\n"
        "<JS_CODE>console.log(1);</JS_CODE>"
    )
    res_tags = parse_ai_coding_response(tagged)
    assert res_tags is not None
    assert res_tags["html"] == "<h1>Hi</h1>"
    assert res_tags["css"] == "h1 { color: green; }"
    assert res_tags["javascript"] == "console.log(1);"

    json_resp = '{"single_code": "```python\\nx = 1\\n```"}'
    res_json = parse_ai_coding_response(json_resp)
    assert res_json is not None
    assert res_json["single_code"] == "x = 1"

    fenced = "```js\nlet a = 2;\n```\n```css\nbody{}\n```"
    res_fenced = parse_ai_coding_response(fenced)
    assert res_fenced is not None
    assert res_fenced["javascript"] == "let a = 2;"
    assert res_fenced["css"] == "body{}"

    assert parse_ai_coding_response("ok") is None
