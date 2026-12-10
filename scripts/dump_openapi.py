import json, pathlib, sys

import app.main as m


def main() -> int:
    spec = m.create_app().openapi()
    out = pathlib.Path(__file__).resolve().parent.parent / 'openapi' / 'openapi.json'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, indent=2, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    print(f"wrote {out.name}: {len(spec['paths'])} paths, {len(spec['components']['schemas'])} schemas")
    for path, ops in sorted(spec['paths'].items()):
        print(' ', ','.join(sorted(k.upper() for k in ops)), path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
