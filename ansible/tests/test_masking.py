import json
from urllib.parse import quote, quote_plus

from zr_runner.masking import MASK, mask_secrets, secret_variants


def test_plain_urlencoded_jsonescaped_forms_are_masked():
    secret = 'pa ss/"wd&é'
    text = " ".join([secret, quote(secret, safe=""), quote_plus(secret), json.dumps(secret)[1:-1],
                     json.dumps(secret, ensure_ascii=False)[1:-1]])
    masked = mask_secrets(text, [secret])
    assert masked == " ".join([MASK] * 5)


def test_empty_secret_masks_nothing_and_none_text_is_safe():
    assert mask_secrets("hello", [""]) == "hello"
    assert mask_secrets("", ["x"]) == ""
    assert secret_variants("") == set()


def test_longer_variant_wins_over_embedded_shorter_one():
    assert mask_secrets("a%20bX", ["a b", "a%20bX"]) == MASK
