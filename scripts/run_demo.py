"""Start an isolated, local-only synthetic preview. No provider keys are used."""
import argparse
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--database', default=str(ROOT / 'work' / 'preview.sqlite3'))
    args = parser.parse_args()
    for role in ('CUSTOMER', 'RM', 'OPERATOR', 'AUTHOR', 'REVIEWER', 'RELEASE'):
        os.environ['RM_' + role + '_TOKEN'] = secrets.token_hex(32)
    os.environ.update(RM_ENABLE_LAB='1', RM_DEFAULT_ASSIGNEE='local-rm',
                      RM_ENABLE_PREVIEW_CONNECT='1', RM_ENABLE_AUDIO='0',
                      RM_ENABLE_TEXT='0', RM_PROVIDER_MODE='disabled',
                      RM_PROVIDER_KILL_SWITCH='1')
    os.environ.pop('OPENAI_API_KEY', None)
    print('Local synthetic preview: temporary customer, RM and operator identities auto-fill in the browser.', flush=True)
    print('Preview identities are exposed only for this local demo. Live provider calls remain disabled.', flush=True)
    print(f'Open http://127.0.0.1:{args.port}/rm — press Ctrl+C to stop.', flush=True)
    sys.argv = ['ai_rm.server', '--database', args.database, '--port', str(args.port)]
    from ai_rm.server import main as serve
    serve()


if __name__ == '__main__':
    main()
