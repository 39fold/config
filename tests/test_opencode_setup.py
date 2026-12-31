"""Check model selection without SSH, Ollama, or changes to user configuration."""

import fnmatch
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'opencode_setup.sh'


def model(maximum, billions, thinking=False):
    return {
        'capabilities': ['completion', 'tools'] + (['thinking'] if thinking else []),
        'model_info': {
            'general.architecture': 'example',
            'example.context_length': maximum,
            'general.parameter_count': billions * 10**9,
        },
        'parameters': 'num_ctx 65536',
    }


class SetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='opencode-setup-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.user = self.root / 'user'
        self.user.mkdir()
        self.ssh_config = self.user / '.ssh/config'
        self.config_dir = self.user / '.config/opencode'
        self.legacy = self.user / '.opencode/opencode.json'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # Substitute paths in a disposable script copy; never change HOME or
        # read/write the real user's SSH files or OpenCode configuration.
        self.script = self.root / 'setup.zsh'
        self.script.write_text(SCRIPT.read_text().replace('$HOME', '$SETUP_TEST_HOME'))
        self.env = dict(os.environ, SETUP_TEST_HOME=str(self.user),
                        TEST_COMMAND_LOG=str(self.root / 'commands.log'),
                        OPENCODE_CONTEXT_LENGTH='max', PYTHONPATH=str(self.root),
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'])
        self.env.pop('XDG_CONFIG_HOME', None)
        self.env.pop('PYTHONSTARTUP', None)
        self.command('ssh-keygen', '''
key = Path(sys.argv[sys.argv.index('-f') + 1])
key.write_text('disposable key fixture')
key.with_suffix('.pub').write_text('disposable public key fixture')
''')
        self.command('ssh-copy-id', '')
        self.inventory = {
            'qwen3.8:27b': model(262144, 27),
            'qwen4:35b-a3b': model(1048576, 56, thinking=True),
        }
        self.create_log = self.root / 'creates.jsonl'
        (self.root / 'sitecustomize.py').write_text(r'''
import io, json, os, urllib.request
from pathlib import Path

models = json.loads(Path('inventory.json').read_text())

def urlopen(request, timeout):
    assert request.full_url.startswith('http://127.0.0.1:11434/')
    assert 0 < timeout <= 60
    if request.full_url.endswith('/api/tags'):
        assert request.get_method() == 'GET'
        result = {'models': [{'name': mid, 'details': info.get('details', {})}
                             for mid, info in models.items()]}
    elif request.full_url.endswith('/api/create'):
        payload = json.loads(request.data)
        assert payload['stream'] is False
        assert set(payload['parameters']) == {'num_ctx'}
        with open('creates.jsonl', 'a') as log:
            log.write(json.dumps(payload) + '\n')
        context = payload['parameters']['num_ctx']
        value = os.environ.get('TEST_REPORTED_CONTEXT', '1.048576e+06') if context == 1048576 else str(context)
        models[payload['model']] = dict(models[payload['from']], parameters='num_ctx   ' + value)
        models[payload['model']]['serving_context_length'] = int(os.environ.get('TEST_SERVING', context))
        result = {'status': 'success'}
    elif request.full_url.endswith('/api/show'):
        result = models[json.loads(request.data)['model']]
        if result.get('unavailable'):
            raise TimeoutError('model unavailable')
        if result.pop('disappears', False):
            response = io.StringIO(json.dumps(result))
            result['unavailable'] = True
            return response
    else:
        raise AssertionError('Unexpected API call: ' + request.full_url)
    return io.StringIO(json.dumps(result))
urllib.request.urlopen = urlopen
''')

    @property
    def creates(self):
        return [json.loads(line) for line in self.create_log.read_text().splitlines()]

    def command(self, name, body):
        script = self.bin / name
        script.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with open(os.environ['TEST_COMMAND_LOG'], 'a') as log:
    log.write(Path(sys.argv[0]).name + '\\n')
''' + body)
        script.chmod(0o755)

    def existing_ssh(self, text='Host server\n    HostName old.example\n'):
        self.ssh_config.parent.mkdir(parents=True, exist_ok=True)
        self.ssh_config.write_text(text)

    def run_setup(self, answers, success=True):
        (self.root / 'inventory.json').write_text(json.dumps(self.inventory))
        result = subprocess.run(['zsh', '-f', str(self.script)], input=answers,
                                text=True, capture_output=True, env=self.env,
                                cwd=self.root, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return result

    def generated_config(self):
        return json.loads((self.config_dir / 'opencode.json').read_text())

    def test_dynamic_recommendations_and_per_model_limits(self):
        self.existing_ssh()
        self.env.pop('OPENCODE_CONTEXT_LENGTH')
        self.inventory = {
            'team/coder:latest': dict(model(32768, 0), details={'parameter_size': '28.5B'}),
            'new-reasoner:v2': dict(model(262144, 33, True), thinking={'values': ['low', 'medium', 'high']}),
            'tiny-coder:small': model(1048576, 1),
            'old-opencode-64k:v1': model(1048576, 70, True),
        }
        result = self.run_setup('y\n1\n\n\n')
        self.assertIn('Recommended PLAN:  new-reasoner:v2', result.stdout)
        self.assertIn('Recommended BUILD: team/coder:latest', result.stdout)
        config = self.generated_config()
        models = config['providers']['ollama']['models']
        self.assertEqual(config['agents']['plan']['model'], 'ollama/new-reasoner-opencode-256k:v2')
        self.assertEqual(config['agents']['build']['model'], 'ollama/team/coder-opencode-32k:latest')
        self.assertEqual(models['team/coder-opencode-32k:latest'], {'limit': {'context': 32768}})
        self.assertEqual(models['new-reasoner-opencode-256k:v2']['body'], {'reasoning_effort': 'medium'})
        self.assertEqual([c['parameters']['num_ctx'] for c in self.creates], [32768, 262144])

    def test_inventory_refresh_and_shared_model(self):
        self.existing_ssh()
        self.run_setup('y\n1\n1\n')
        self.inventory = {'new-embedded-coder:latest': model(16384, 7)}
        self.run_setup('y\n1\ny\n1\n')
        config = self.generated_config()
        for agent in config['agents'].values():
            self.assertEqual(agent['model'], 'ollama/new-embedded-coder-opencode-16k:latest')
        self.assertEqual(len(self.creates), 2)
        self.assertEqual(set(config['providers']['ollama']['models']),
                         {'new-embedded-coder:latest', 'new-embedded-coder-opencode-16k:latest'})

    def test_all_compatible_tags_get_settings_without_more_server_writes(self):
        self.existing_ssh()
        self.inventory.update({
            'other:latest': dict(model(262144, 7, True), serving_context_length=32768,
                                 thinking={'values': ['low', 'high']}),
            'other-opencode-128k:latest': dict(model(262144, 7, True),
                                              parameters='num_ctx 1.31072e+05'),
            'small:latest': model(8192, 3),
            'no-window:latest': dict(model(65536, 2, True), parameters=''),
            'vectors': {'capabilities': ['embedding']},
        })
        self.run_setup('y\n1\n1\n')
        provider = self.generated_config()['providers']['ollama']
        self.assertEqual(provider['body'], {'temperature': 0.2})
        entries = provider['models']
        alias = 'qwen4-opencode-1024k:35b-a3b'
        self.assertEqual(set(entries), (set(self.inventory) - {'vectors'}) | {alias})
        self.assertEqual(entries['other:latest'], {
            'limit': {'context': 32768}, 'body': {'reasoning_effort': 'low'}})
        self.assertEqual(entries['other-opencode-128k:latest']['limit']['context'], 131072)
        self.assertEqual(entries['small:latest'], {'limit': {'context': 8192}})
        self.assertEqual(entries['no-window:latest'], {'body': {'reasoning_effort': 'medium'}})
        self.assertEqual(entries['qwen4:35b-a3b']['limit']['context'], 65536)
        self.assertEqual(entries[alias]['limit']['context'], 1048576)
        self.assertEqual([c['model'] for c in self.creates], [alias])

    def test_mismatched_serving_limit_does_not_replace_active_config(self):
        self.existing_ssh()
        self.config_dir.mkdir(parents=True)
        path = self.config_dir / 'opencode.json'
        path.write_text('previous')
        self.env['TEST_SERVING'] = '65536'
        result = self.run_setup('y\n1\ny\n1\n', success=False)
        self.assertIn('serves 65536', result.stderr)
        self.assertEqual(path.read_text(), 'previous')

    def test_manual_list_skips_unusable_models_and_keeps_stable_indices(self):
        self.existing_ssh()
        self.inventory = {
            'missing': {'unavailable': True},
            'vectors': {'capabilities': ['embedding', 'tools']},
            'a': dict(model(4096, 7, True), thinking={'values': [False, True]}),
            'chat': {'capabilities': ['completion']},
            'ambiguous': dict(model(1, 0), model_info={'a.context_length': 8, 'b.context_length': 16}),
            'b': dict(model(8192, 8, True), model_info={'custom.context_length': 8192},
                      thinking={'values': [False, 'off', 'low', 'high', 'xhigh']}),
        }
        result = self.run_setup('y\n1\n2\n1\n2\n')
        for mid in ('missing', 'vectors', 'chat', 'ambiguous'):
            self.assertIn('Skipping ' + mid, result.stderr)
        self.assertIn('1) a (', result.stdout)
        self.assertIn('2) b (', result.stdout)
        config = self.generated_config()
        self.assertEqual(config['agents']['plan']['model'], 'ollama/a-opencode-4k:latest')
        self.assertEqual(config['agents']['build']['model'], 'ollama/b-opencode-8k:latest')
        models = config['providers']['ollama']['models']
        self.assertEqual(models['a-opencode-4k:latest']['body']['reasoning_effort'], 'medium')
        self.assertEqual(models['b-opencode-8k:latest']['body']['reasoning_effort'], 'low')

    def test_no_eligible_models_or_invalid_selection_never_creates_aliases(self):
        self.existing_ssh()
        self.run_setup('y\n1\n2\n0\n1\n', success=False)
        self.inventory = {'only': {'capabilities': ['embedding']}}
        result = self.run_setup('y\n1\n1\n', success=False)
        self.assertIn('No Ollama models', result.stderr)
        self.assertFalse(self.create_log.exists())
        self.assertFalse((self.config_dir / 'opencode.json').exists())

    def test_numeric_context_validated_for_both_before_creating(self):
        self.existing_ssh()
        self.env['OPENCODE_CONTEXT_LENGTH'] = '300000'
        self.run_setup('y\n1\n2\n1\n2\n', success=False)
        self.assertFalse(self.create_log.exists())
        self.env['OPENCODE_CONTEXT_LENGTH'] = '50000'
        self.run_setup('y\n1\n2\n1\n2\n')
        self.assertEqual([c['parameters']['num_ctx'] for c in self.creates], [50000, 50000])
        self.assertIn('50000tokens', self.generated_config()['model'])

    def test_model_removed_during_selection_preserves_existing_configuration(self):
        self.existing_ssh()
        self.config_dir.mkdir(parents=True)
        path = self.config_dir / 'opencode.json'
        path.write_text('previous')
        self.inventory['qwen4:35b-a3b']['disappears'] = True
        result = self.run_setup('y\n1\ny\n2\n2\n1\n', success=False)
        self.assertIn('Cannot recheck qwen4:35b-a3b', result.stderr)
        self.assertFalse(self.create_log.exists())
        self.assertEqual(path.read_text(), 'previous')

    def test_million_token_context_accepts_equivalent_numeric_formats(self):
        self.existing_ssh()
        for value in ['1048576', '1048576.0', '1.048576e+06', '1.048576E+6']:
            with self.subTest(value=value):
                self.env['TEST_REPORTED_CONTEXT'] = value
                confirm = 'y\n' if (self.config_dir / 'opencode.json').exists() else ''
                self.run_setup('y\n1\n' + confirm + '2\n2\n1\n')
                self.assertEqual([c['parameters']['num_ctx'] for c in self.creates[-2:]], [262144, 1048576])
                models = self.generated_config()['providers']['ollama']['models']
                self.assertEqual(models['qwen3.8-opencode-256k:27b']['limit']['context'], 262144)
                self.assertEqual(models['qwen4-opencode-1024k:35b-a3b']['limit']['context'], 1048576)

    def test_existing_alias_accepts_scientific_notation_without_recreation(self):
        self.existing_ssh()
        self.inventory['qwen4-opencode-1024k:35b-a3b'] = dict(
            self.inventory.pop('qwen4:35b-a3b'), parameters='num_ctx 1.048576e+06')
        self.run_setup('y\n1\n2\n2\n1\n')
        self.assertEqual(len(self.creates), 1)
        self.assertEqual(self.creates[0]['from'], 'qwen3.8:27b')
        self.assertEqual(self.generated_config()['agents']['plan']['model'], 'ollama/qwen4-opencode-1024k:35b-a3b')

    def test_wrong_fractional_or_invalid_values_still_fail(self):
        self.existing_ssh()
        for value in [
            '65536', '1.048575e+06', '1048576.5',
            '1048576.0000000000000001', 'NaN', 'sNaN', 'Infinity',
            '-Infinity', 'null', '"1048576"', '',
        ]:
            with self.subTest(value=value):
                self.env['TEST_REPORTED_CONTEXT'] = value
                result = self.run_setup('y\n1\n2\n2\n1\n', success=False)
                self.assertIn('did not retain num_ctx=1048576', result.stderr)
                self.assertIn('reported:', result.stderr)
                self.assertFalse((self.config_dir / 'opencode.json').exists())

    def test_fresh_setup_creates_both_global_files_and_valid_ssh_config(self):
        self.run_setup('new.example\ntester\n\n3\n1\n')
        self.assertTrue((self.config_dir / 'AGENTS.md').is_file())
        self.assertFalse(self.legacy.exists())
        self.assertEqual(self.ssh_config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.ssh_config.parent.stat().st_mode & 0o777, 0o700)
        # ssh -G parses the actual output without connecting to a server.
        parsed = subprocess.run(['ssh', '-F', str(self.ssh_config), '-G', 'server'],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertIn('hostname new.example\n', parsed.stdout)
        self.assertIn('user tester\n', parsed.stdout)
        forwarding = next(line for line in parsed.stdout.splitlines() if line.startswith('localforward '))
        self.assertEqual(forwarding.replace('[', '').replace(']', '').split()[1:],
                         ['127.0.0.1:11434', '127.0.0.1:11434'])
        models = self.generated_config()['providers']['ollama']['models']
        self.assertEqual(models['qwen4-opencode-1024k:35b-a3b']['limit']['context'], 1048576)

    def test_ssh_replacement_preserves_other_hosts_match_blocks_and_precedence(self):
        prefix = '# User settings\n'
        suffix = ('Match host other\n    Compression yes\n'
                  'Host other\n    HostName other.example\n'
                  'Host *\n    ServerAliveInterval 99\n')
        self.existing_ssh(prefix + '  hOsT = server # old entry\n    HostName old.example\n' + suffix)
        self.ssh_config.chmod(0o640)
        self.run_setup('n\nnew.example\ntester\n\n2\n')
        written = self.ssh_config.read_text()
        self.assertTrue(written.startswith(prefix + 'Host server\n'))
        self.assertTrue(written.endswith(suffix))
        self.assertNotIn('old.example', written)
        self.assertEqual(self.ssh_config.stat().st_mode & 0o777, 0o640)
        parsed = subprocess.run(['ssh', '-F', str(self.ssh_config), '-G', 'server'],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertIn('serveraliveinterval 60\n', parsed.stdout)

    def test_new_ssh_entry_precedes_wildcard_defaults(self):
        self.existing_ssh('Host *\n    HostName fallback.example\n')
        self.run_setup('new.example\ntester\n\n2\n')
        self.assertTrue(self.ssh_config.read_text().startswith('Host server\n'))
        self.assertTrue(self.ssh_config.read_text().endswith('Host *\n    HostName fallback.example\n'))

    def test_duplicate_server_blocks_are_replaced_without_removing_other_hosts(self):
        self.existing_ssh('Host server\n    HostName old-one.example\n'
                          'Host other\n    HostName other.example\n'
                          'Host server\n    HostName old-two.example\n')
        self.run_setup('n\nnew.example\ntester\n\n2\n')
        written = self.ssh_config.read_text()
        self.assertEqual(written.count('Host server\n'), 1)
        self.assertTrue(written.endswith('Host other\n    HostName other.example\n'))

    def test_tilde_key_path_is_expanded(self):
        self.existing_ssh()
        self.run_setup('n\nnew.example\ntester\n~/.ssh/custom-key\n2\n')
        self.assertTrue((self.user / '.ssh/custom-key').exists())
        self.assertIn(f'IdentityFile "{self.user}/.ssh/custom-key"', self.ssh_config.read_text())

    def test_reusing_ssh_config_does_not_change_it_or_copy_keys(self):
        original = 'Host server\n    HostName old.example\n'
        self.existing_ssh(original)
        self.run_setup('y\n2\n')
        self.assertEqual(self.ssh_config.read_text(), original)
        self.assertFalse((self.root / 'commands.log').exists())

    def test_ssh_config_symlink_and_key_path_with_spaces_are_preserved(self):
        self.ssh_config.parent.mkdir()
        target = self.root / 'shared_ssh_config'
        target.write_text('Host server\n    HostName old.example\n')
        self.ssh_config.symlink_to(target)
        key = self.user / 'key with spaces'
        key.write_text('disposable key fixture')
        self.run_setup(f'n\nnew.example\ntester\n{key}\n2\n')
        self.assertTrue(self.ssh_config.is_symlink())
        parsed = subprocess.run(['ssh', '-F', str(self.ssh_config), '-G', 'server'],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertIn(f'identityfile {key}\n', parsed.stdout)

    def test_xdg_config_home_applies_to_both_files(self):
        self.existing_ssh()
        self.config_dir = self.root / 'custom-config/opencode'
        self.env['XDG_CONFIG_HOME'] = str(self.config_dir.parent)
        self.run_setup('y\n3\n1\n')
        self.assertTrue((self.config_dir / 'AGENTS.md').is_file())
        self.generated_config()
        self.assertFalse((self.user / '.config/opencode').exists())

    def test_legacy_config_is_backed_up_after_generation(self):
        self.existing_ssh()
        self.legacy.parent.mkdir()
        self.legacy.write_text('old config with custom settings')
        self.run_setup('y\n1\ny\n1\n')
        self.generated_config()
        self.assertFalse(self.legacy.exists())
        backups = list(self.legacy.parent.glob('opencode.json.backup.*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), 'old config with custom settings')

    def test_shared_global_and_legacy_directory_keeps_new_config_active(self):
        self.existing_ssh()
        self.legacy.parent.mkdir()
        self.legacy.write_text('old config')
        self.config_dir.parent.mkdir()
        self.config_dir.symlink_to(self.legacy.parent, target_is_directory=True)
        self.run_setup('y\n1\ny\n1\n')
        self.generated_config()
        self.assertTrue(self.legacy.samefile(self.config_dir / 'opencode.json'))
        self.assertEqual(list(self.legacy.parent.glob('opencode.json.backup.*')), [])

    def test_declining_regeneration_preserves_existing_and_legacy_configs(self):
        self.existing_ssh()
        self.legacy.parent.mkdir()
        self.legacy.write_text('legacy config')
        self.config_dir.mkdir(parents=True)
        (self.config_dir / 'opencode.json').write_text('global config')
        self.run_setup('y\n1\nn\n')
        self.assertEqual(self.legacy.read_text(), 'legacy config')
        self.assertEqual((self.config_dir / 'opencode.json').read_text(), 'global config')
        self.assertFalse((self.root / 'commands.log').exists())

    def test_model_validation_failure_preserves_configs(self):
        self.existing_ssh()
        self.legacy.parent.mkdir()
        self.legacy.write_text('legacy config')
        self.config_dir.mkdir(parents=True)
        (self.config_dir / 'opencode.json').write_text('global config')
        self.env['OPENCODE_CONTEXT_LENGTH'] = '2000000'
        self.run_setup('y\n1\ny\n1\n', success=False)
        self.assertEqual(self.legacy.read_text(), 'legacy config')
        self.assertEqual((self.config_dir / 'opencode.json').read_text(), 'global config')

    def test_permissions_block_plan_mutations_and_require_build_shell_approval(self):
        self.existing_ssh()
        self.run_setup('y\n1\n1\n')
        config = self.generated_config()

        def effect(agent, action, resource):
            result = 'allow'  # OpenCode's base policy
            rules = config['permissions'] + config['agents'][agent]['permissions']
            for rule in rules:
                if fnmatch.fnmatchcase(action, rule['action']) and fnmatch.fnmatchcase(resource, rule['resource']):
                    result = rule['effect']
            return result

        for command in ['find . -delete', 'cat .env', 'rg --pre script secret',
                        'head .env', 'git diff --output=.env', 'git pull']:
            self.assertEqual(effect('plan', 'shell', command), 'deny')
            self.assertEqual(effect('build', 'shell', command), 'ask')
        self.assertEqual(effect('plan', 'edit', 'file.txt'), 'deny')
        self.assertEqual(effect('plan', 'subagent', 'general'), 'deny')
        self.assertEqual(effect('plan', 'read', 'file.txt'), 'allow')
        self.assertEqual(effect('plan', 'grep', 'pattern'), 'allow')
        self.assertEqual(effect('build', 'edit', 'file.txt'), 'allow')
        for agent in ['build', 'plan']:
            for path in ['.env', '.env.local', 'nested/.env']:
                self.assertEqual(effect(agent, 'read', path), 'deny')
                self.assertEqual(effect(agent, 'edit', path), 'deny')
            self.assertEqual(effect(agent, 'edit', 'deno.lock'), 'deny')

    def test_config_sets_low_temperature_and_model_specific_thinking(self):
        self.existing_ssh()
        self.run_setup('y\n1\n1\n')
        config = self.generated_config()
        models = config['providers']['ollama']['models']
        self.assertEqual(config['providers']['ollama']['body'], {'temperature': 0.2})
        self.assertEqual(config['model'], config['agents']['build']['model'])
        self.assertEqual(models['qwen4-opencode-1024k:35b-a3b']['body'], {'reasoning_effort': 'medium'})
        for agent in config['agents'].values():
            self.assertNotIn('#', agent['model'])
            self.assertIn(agent['model'].removeprefix('ollama/'), models)

    def test_regeneration_removes_old_zero_temperature_configuration(self):
        self.existing_ssh()
        self.config_dir.mkdir(parents=True)
        (self.config_dir / 'opencode.json').write_text(json.dumps({
            'agents': {'build': {'model': 'ollama/old#zero-temperature'}},
            'providers': {'ollama': {'models': {
                'old': {'variants': [{'id': 'zero-temperature', 'body': {'temperature': 0}}]},
            }}},
        }))
        self.run_setup('y\n1\ny\n1\n')
        config = self.generated_config()
        self.assertNotIn('zero-temperature', json.dumps(config))
        self.assertEqual(config['providers']['ollama']['body']['temperature'], 0.2)


if __name__ == '__main__':
    unittest.main()
