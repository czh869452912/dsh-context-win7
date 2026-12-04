"""Reproduce the Chromium 108 CSS compatibility patch for dsh-context 0.90.1."""
import argparse
import hashlib
from pathlib import Path
import re


UPSTREAM_SHA256 = "6529fbb6d20b67b0b438ebf55692780fcdea77bcaae4726cba240ebb5615b927"
# sRGB readings of the published OKLCH palette in modern Chromium.
PALETTE = {
    "red-500": "#fb2c36",
    "orange-500": "#ff6900",
    "amber-500": "#fe9a00",
    "green-500": "#00c950",
    "teal-500": "#00bba7",
    "blue-500": "#2b7fff",
    "indigo-500": "#615fff",
    "violet-500": "#8e51ff",
    "purple-500": "#ad46ff",
    "pink-500": "#f6339a",
    "slate-400": "#90a1b9",
    "neutral-500": "#737373",
}
CATEGORIES = {
    "system": "indigo",
    "tools": "amber",
    "user": "green",
    "inject": "purple",
    "skill": "orange",
    "assistant": "blue",
    "tool": "teal",
}


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("unexpected upstream client fragment: " + old)
    return source.replace(old, new)


def mix(token, percent):
    return f"color-mix(in srgb, var(--{token}) {percent}%, transparent)"


def adapt(source):
    if hashlib.sha256(source).hexdigest() != UPSTREAM_SHA256:
        raise ValueError("expected the published dsh-context 0.90.1 lib/client.js")
    code = source.decode("utf-8")
    palette = re.search(r":root,:host\{--spacing:4px;[^}]+\}", code).group()
    if set(re.findall(r"--color-([\w-]+):oklch\(", palette)) != set(PALETTE):
        raise ValueError("unexpected upstream palette")
    overrides = "".join(f"--color-{name}:{value};" for name, value in PALETTE.items())
    styles = ["@supports not (color:oklch(55.6% 0 none)){:root,:host{" + overrides + "}}"]

    for percent in (12, 26):
        color = mix("color-neutral-500", percent)
        # The same 12% mix also occurs in a stylesheet. Match the JS literal.
        code = replace_once(code, f"`{color}`", f"`var(--lc-turn-fill-{percent})`")
        styles.append(f".lc-turns{{--lc-turn-fill-{percent}:{color}}}")

    extra = {
        "panel-fill": mix("dsw-alias-label-secondary", 8),
        "ledger-rest": mix("color-neutral-500", 40),
    }
    for name, color in extra.items():
        code = replace_once(code, f"`{color}`", f"`var(--lc-{name})`")
    styles.append(":root,:host{" + "".join(f"--lc-{name}:{color};" for name, color in extra.items()) + "}")

    rank = "${Math.max(38,100-e*21)}"
    code = replace_once(code, f"`{mix('color-teal-500', rank)}`", f"`var(--lc-tool-shade-{rank})`")
    styles.append(":root,:host{" + "".join(
        f"--lc-tool-shade-{percent}:{mix('color-teal-500', percent)};" for percent in (100, 79, 58, 38)
    ) + "}")

    for css_property, percent in (("background", 14), ("borderColor", 45)):
        old = f"{css_property}:`color-mix(in srgb, ${{he[e]}} {percent}%, transparent)`"
        code = replace_once(code, old, f"{css_property}:`var(--lc-tag-${{e}}-{percent})`")
    styles.append(":root,:host{" + "".join(
        f"--lc-tag-{category}-{percent}:{mix('color-' + color + '-500', percent)};"
        for category, color in CATEGORIES.items() for percent in (14, 45)
    ) + "}")
    return replace_once(code, palette, palette + "".join(styles)).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = adapt(args.upstream.read_bytes())
    args.output.write_bytes(result)
    print(hashlib.sha256(result).hexdigest())


if __name__ == "__main__":
    main()
