"""Exercise bootstrap branches with mocked apt/download/build commands."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


MOCK = r'''#!/usr/bin/python3
import json, os, pathlib, subprocess, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
root = pathlib.Path(os.environ['MOCK_ROOT'])
with (root/'commands.jsonl').open('a') as f:
    f.write(json.dumps([name]+args)+'\n')
if name == 'sudo':
    sys.exit(subprocess.run(args).returncode)
elif name == 'dpkg-query':
    if args[-1] == 'python3-opencv' and os.environ.get('MOCK_MISSING') and not (root/'installed').exists():
        sys.exit(1)
    print('installed', end='')
elif name == 'apt-cache':
    print('Candidate: (none)')
elif name == 'curl':
    if '-o' in args:
        pathlib.Path(args[args.index('-o')+1]).write_text('mock deb')
    else:
        print(json.dumps({'tag_name':'1.0.0'}))
elif name == 'apt-get':
    if 'install' in args and 'python3-opencv' in args:
        if os.environ.get('MOCK_INSTALL_FAIL'):
            sys.exit(17)
        (root/'installed').touch()
elif name == 'colcon':
    p=pathlib.Path.cwd()/'install';p.mkdir(exist_ok=True)
    (p/'local_setup.bash').write_text('# mock install\n')
'''


@pytest.fixture
def workspace(tmp_path):
    package = Path(__file__).resolve().parents[1]
    root = tmp_path / 'recipient workspace'
    target = root / 'src/rgbd_foundationpose_ros'
    shutil.copytree(package / 'config', target / 'config')
    (root / 'scripts').mkdir()
    script = root / 'scripts/prepare_rgbd_recorder.sh'
    shutil.copy2(package.parents[1] / 'scripts/prepare_rgbd_recorder.sh', script)
    shutil.copy2(package.parents[1] / 'scripts/init_hmobot_config.sh', root / 'scripts')
    device = root / 'device.json'
    upload = root / 'upload.json'
    device.write_text('{"sn":"SN000001"}')
    upload.write_text('{}')
    tools = tmp_path / 'mock_bin'
    tools.mkdir()
    for name in ('sudo', 'apt-get', 'apt-cache', 'dpkg-query', 'dpkg',
                 'curl', 'add-apt-repository', 'colcon'):
        p = tools / name
        p.write_text(MOCK)
        p.chmod(0o755)
    prefix = tmp_path / 'ros'
    prefix.mkdir()
    (prefix / 'setup.bash').write_text('# mock ROS setup\n')
    env = dict(os.environ, PATH=str(tools) + ':' + os.environ['PATH'],
               MOCK_ROOT=str(tmp_path), RGBD_ROS_PREFIX=str(prefix),
               RGBD_DEVICE_CONFIG=str(device), RGBD_UPLOAD_CONFIG=str(upload))
    return root, script, env, tmp_path


def run_setup(fixture, **extra):
    _, script, env, _ = fixture
    return subprocess.run(['bash', str(script)], env=dict(env, **extra),
                          capture_output=True, text=True, timeout=25)


def commands(fixture):
    return [json.loads(line) for line in (fixture[3] / 'commands.jsonl').read_text().splitlines()]


def test_installed_dependencies_never_download_and_build_is_reused(workspace):
    first = run_setup(workspace)
    assert first.returncode == 0, first.stdout + first.stderr
    second = run_setup(workspace)
    assert second.returncode == 0, second.stdout + second.stderr
    assert 'SETUP_REUSED' in second.stdout
    names = [cmd[0] for cmd in commands(workspace)]
    assert names.count('colcon') == 1
    build = next(command for command in commands(workspace) if command[0] == 'colcon')
    assert '--cmake-clean-cache' in build
    assert '-DPython3_EXECUTABLE=/usr/bin/python3' in build
    assert '-DPYTHON_EXECUTABLE=/usr/bin/python3' in build
    assert 'curl' not in names and 'apt-get' not in names


def test_missing_dependency_is_installed_once(workspace):
    first = run_setup(workspace, MOCK_MISSING='1')
    assert first.returncode == 0, first.stdout + first.stderr
    after_first = commands(workspace)
    assert any(c[0] == 'curl' for c in after_first)
    assert any(c[0] == 'apt-get' and 'python3-opencv' in c for c in after_first)
    second = run_setup(workspace, MOCK_MISSING='1')
    assert second.returncode == 0, second.stdout + second.stderr
    later = commands(workspace)[len(after_first):]
    assert not any(c[0] in ('curl', 'apt-get', 'colcon') for c in later)


def test_failed_install_does_not_mark_setup_complete(workspace):
    result = run_setup(workspace, MOCK_MISSING='1', MOCK_INSTALL_FAIL='1')
    assert result.returncode != 0
    assert not (workspace[0] / 'install/.rgbd_setup_current').exists()
    assert not any(c[0] == 'colcon' for c in commands(workspace))


def test_build_ignores_python_on_path(workspace):
    tools = workspace[3] / 'mock_bin'
    python = tools / 'python3'
    python.write_text('#!/bin/sh\necho "unexpected Python from PATH" >&2\nexit 97\n')
    python.chmod(0o755)
    result = run_setup(workspace, PYTHONHOME=str(workspace[3] / 'nonexistent'))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'SETUP_READY' in result.stdout
    assert 'unexpected Python from PATH' not in result.stderr
