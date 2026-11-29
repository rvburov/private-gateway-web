#!/usr/bin/env python3
"""Синхронизировать авторитетный макет, сохраняя адаптер постоянного iframe."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "frontend/public/client"
PENDING = "SOURCE_SHA_PENDING"


def replace_once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError(f"Изменился участок адаптации контроллера: {before[:80]}")
    return source.replace(before, after, 1)


def adapted_controller(source: str) -> str:
    # Эти точки подключения уже использовал runtime сайта. Текущая логика
    # клиента, включая скрытие флага и формы входа, сохраняется целиком.
    source = replace_once(source,
        'return file + "?section=" + targetSection + "&device=" + sectionDevice(targetSection, dev || device);',
        'return file + "?section=" + targetSection + "&device=" + sectionDevice(targetSection, dev || device) + (params.get("embed") === "1" ? "&thumb=1&embed=1" : "");')
    source = replace_once(source,
        "new ResizeObserver(resize).observe(el);",
        "el._resizeObserver = new ResizeObserver(resize);\n    el._resizeObserver.observe(el);")
    return replace_once(source,
        "window.PG = { boards: BOARDS, icon: icon, applyState: applyState, setState: setState, toast: toast };",
        """window.PG = {
    boards: BOARDS, icon: icon, applyState: applyState, setState: setState, toast: toast,
    frameFor: frameFor, renderIcons: renderIcons,
    resolveAsset: function (reference) { return reference; },
    dispose: function (app, options) {
      if (!options || !options.keepConnection) { clearTimeout(app._connect); }
      app._pending = null;
      app.querySelectorAll(".pg-island").forEach(function (island) {
        if (island._resizeObserver) { island._resizeObserver.disconnect(); }
      });
      app.querySelectorAll(".toast").forEach(function (item) { clearTimeout(item._timer); });
    }
  };""")


def sync(client: Path, commit: str | None) -> None:
    client = client.resolve()
    source = client / "docs/design/html"
    selected = ["docs/design/html", "shared/specifications/localization", "shared/specifications/icons/app.iconset"]
    if commit is not None:
        if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            raise ValueError("Нужен полный SHA коммита клиента")
        subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=client, check=True)
        subprocess.run(["git", "diff", "--exit-code", commit, "--", *selected], cwd=client, check=True)
    if len(list((source / "boards").glob("*.html"))) != 26:
        raise ValueError("Источник должен содержать 26 досок")

    files: dict[str, dict[str, str]] = {}

    def read(path: Path) -> bytes:
        if commit is None:
            return path.read_bytes()
        relative = str(path.relative_to(client))
        return subprocess.check_output(["git", "show", f"{commit}:{relative}"], cwd=client)

    def copy(path: Path, destination: Path, *, adapt: bool = False) -> None:
        raw = read(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if adapt:
            destination.write_text(adapted_controller(raw.decode()))
        else:
            destination.write_bytes(raw)
        files[str(destination.relative_to(ROOT))] = {
            "source": str(path.relative_to(client)),
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "export_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        }

    paths = sorted(source.rglob("*")) if commit is None else [
        client / name for name in subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", commit, "--", "docs/design/html"], cwd=client, text=True).splitlines()
    ]
    for path in paths:
        if (commit is None and not path.is_file()) or path.name == "README.md":
            continue
        relative = path.relative_to(source)
        if relative.parts[0] not in {"boards", "assets"} and str(relative) != "index.html":
            continue
        copy(path, TARGET / relative, adapt=str(relative) == "assets/app.js")
    # Доска дизайн-системы ссылается на эти два исходных размера вне каталога
    # макета. Публикуем только сами значки, не дерево исходников клиента.
    for name in ["icon_16x16.png", "icon_32x32.png"]:
        relative = Path("shared/specifications/icons/app.iconset") / name
        copy(client / relative, ROOT / "frontend/public" / relative)

    language = TARGET / "assets/language.js"
    code = language.read_text()
    match = re.search(r"var dictionary = (\{.*?\n\});", code, re.S)
    if match is None:
        raise ValueError("Не найден словарь адаптера языка")
    dictionary = json.loads(match.group(1))
    ru_raw = read(client / "shared/specifications/localization/ru.json")
    en_raw = read(client / "shared/specifications/localization/en.json")
    ru = json.loads(ru_raw)
    en = json.loads(en_raw)
    for key, value in ru.items():
        if isinstance(value, str) and isinstance(en.get(key), str):
            dictionary[value] = en[key]
    code = code[:match.start(1)] + json.dumps(dictionary, ensure_ascii=False, indent=2) + code[match.end(1):]
    code = re.sub(r" \* commit [^,\n]+, plus mockup-only labels\.",
                  f" * commit {commit or PENDING}, plus mockup-only labels.", code, count=1)
    language.write_text(code)
    subprocess.run(["python3", str(TARGET / "build-runtime.py")], check=True)
    (TARGET / "source.json").write_text(json.dumps({
        "repository": "rvburov/private-gateway-client",
        "commit": commit,
        "prepared": commit is None,
        "source": "docs/design/html",
        "files": files,
        "adapters_preserved": ["runtime.html", "assets/runtime.js", "assets/embed.js", "assets/embed.css"],
        "localization": {"ru_sha256": hashlib.sha256(ru_raw).hexdigest(), "en_sha256": hashlib.sha256(en_raw).hexdigest(),
                         "adapter": "assets/language.js", "mockup_only_labels_preserved": True},
    }, ensure_ascii=False, indent=2) + "\n")
    if commit is not None:
        for name in ["docs/sources/frontend-reuse.md", "docs/roadmap/AGENT-DECISIONS.md", "docs/REFERENCE-REVIEW.md"]:
            path = ROOT / name
            path.write_text(path.read_text().replace(PENDING, commit))
    print(f"Синхронизировано {len(files)} файлов; источник: {commit or 'подготовка без коммита'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source-commit")
    mode.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    sync(args.client, args.source_commit)
