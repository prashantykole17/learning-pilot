"""Set up and run Learning Pilot from a local checkout using only Python."""

import argparse
import hashlib
import os
import subprocess
import sys
import venv
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ENVIRONMENT = ROOT / '.venv'


def setup_environment(with_semantic):
    python = ENVIRONMENT / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        print('Creating the project Python environment...', flush=True)
        venv.EnvBuilder(with_pip=True).create(ENVIRONMENT)

    requirements = ['requirements.txt', 'requirements-coach.txt']
    if with_semantic:
        requirements.append('requirements-semantic.txt')
    fingerprint = hashlib.sha256(b'\0'.join((ROOT / name).read_bytes() for name in requirements)).hexdigest()
    stamp = ENVIRONMENT / ('.learning-pilot-semantic' if with_semantic else '.learning-pilot-core')
    setup_env = os.environ.copy()
    setup_env.pop('OPENAI_API_KEY', None)
    setup_env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    if not stamp.is_file() or stamp.read_text(encoding='ascii') != fingerprint:
        print('Installing Learning Pilot dependencies...', flush=True)
        arguments = [argument for name in requirements for argument in ('-r', name)]
        subprocess.run([str(python), '-m', 'pip', 'install', '--quiet', *arguments],
                       cwd=ROOT, env=setup_env, check=True)
        stamp.write_text(fingerprint, encoding='ascii')

    if with_semantic:
        print('Preparing the local semantic search model...', flush=True)
        subprocess.run([str(python), '-m', 'learning_pilot.embeddings'], cwd=ROOT, env=setup_env, check=True)
    return python


def main():
    parser = argparse.ArgumentParser(description='Install dependencies and start Learning Pilot locally.')
    parser.add_argument('--offline', action='store_true', help='Start without OpenAI or public MCP research.')
    parser.add_argument('--with-semantic', action='store_true', help='Install the optional local semantic search model.')
    parser.add_argument('--port', type=int, default=4173, help='Local HTTP port. Use 0 to select an available port.')
    parser.add_argument('--database', type=Path, help='Use an alternate SQLite file.')
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error('Learning Pilot requires Python 3.11 or later.')
    if not 0 <= args.port <= 65535:
        parser.error('--port must be between 0 and 65535.')

    try:
        python = setup_environment(args.with_semantic)
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Learning Pilot setup failed: {error}\n')
    except KeyboardInterrupt:
        return 130

    command = [str(python), '-m', 'learning_pilot', '--port', str(args.port)]
    if args.with_semantic:
        command.append('--semantic-library')
    if args.database is not None:
        command.extend(('--database', str(args.database.expanduser().resolve())))
    environment = os.environ.copy()
    if args.offline:
        environment['LEARNING_PILOT_DISABLE_AI'] = '1'
        environment.pop('OPENAI_API_KEY', None)
    else:
        command.append('--prompt-key')
    try:
        return subprocess.run(command, cwd=ROOT, env=environment).returncode
    except OSError as error:
        parser.exit(1, f'Learning Pilot could not start: {error}\n')
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
