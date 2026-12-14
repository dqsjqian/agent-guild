"""End-to-end contracts using temporary homes, never real client settings."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import ag
from ag_brief import summarize
from ag_memory import Memory
from ag_mcp import Server
from ag_search import search, compact
from ag_storage import StorageError
import ag_turns as turns

CLI = Path(__file__).resolve().with_name('ag.py')


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guild tests ')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / 'local guild'
        self.root.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        AGENT_GUILD_DIR=str(self.root), AG_HOST_ID='demo', PYTHONUTF8='1',
                        PYTHONDONTWRITEBYTECODE='1')
        self.store = Memory(self.root)

    def call(self, *args, data='', code=0, env=None, cli=CLI):
        proc = subprocess.run([sys.executable, str(cli), *args], input=data, cwd=self.home,
                              env=env or self.env, capture_output=True, text=True,
                              encoding='utf-8', timeout=30)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stdout

    def cmd(self, *args, **kw):
        return json.loads(self.call(*args, **kw).splitlines()[-1])

    def put(self, text='violet', **kw):
        return self.store.commit(ag, 'tone', author='writer', source='meeting', text=text, **kw)

    def note(self, path, text):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding='utf-8')
        return dest


class FactTests(Base):
    def test_read_only_on_empty(self):
        self.assertEqual(search(self.root, 'hello')['hits'], [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_preview_and_provenance(self):
        self.assertEqual(self.put(preview=True)[0], 'add')
        self.assertEqual(list(self.root.iterdir()), [])
        _, old = self.put()
        before = (self.root / old.citation()).read_bytes()
        self.assertEqual(self.put(expected=1)[0], 'noop')
        _, new = self.put('blue', expected=1)
        self.assertEqual(new.revision, 2)
        self.assertEqual(new.previous, hashlib.sha256(before).hexdigest())
        self.assertEqual(search(self.root, 'violet')['hits'], [])
        self.assertEqual(search(self.root, 'blue')['hits'][0]['source'], 'meeting')

    def test_cli_stale_and_retire(self):
        self.put()
        args = ['tone', '--agent', 'two', '--source', 'demo']
        result = self.cmd('memory', 'put', *args, data='new', code=1)
        self.assertEqual(result['error'], 'revision_conflict')
        self.cmd('memory', 'retire', *args, '--expected-revision', '1')
        self.assertEqual(self.cmd('memory', 'status')['counts']['retired'], 1)
        self.assertNotIn('fact', self.cmd('memory', 'get', 'tone'))
        self.assertFalse(search(self.root, 'violet')['hits'])
        self.assertRaises(StorageError, self.put)

    def test_concurrent_writers(self):
        self.put()
        command = [sys.executable, str(CLI), 'memory', 'put', 'tone', '--source', 'review',
                   '--expected-revision', '1', '--agent', 'writer']
        jobs = [subprocess.Popen(command, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE) for _ in range(4)]
        for i, job in enumerate(jobs):
            job.stdin.write(f'edit {i}'.encode())
            job.stdin.close()
            job.stdin = None
        replies = [json.loads(job.communicate(timeout=20)[0]) for job in jobs]
        self.assertEqual(sum(r['ok'] for r in replies), 1)
        self.assertEqual(sum(r.get('error') == 'revision_conflict' for r in replies), 3)

    def test_time_and_project_shadow(self):
        self.put()
        blue = Memory(self.root, 'blue')
        _, record = blue.commit(ag, 'tone', text='cyan', source='review', author='one')
        self.assertFalse(search(self.root, 'cyan')['hits'])
        self.assertFalse(search(self.root, 'cyan', project='red')['hits'])
        self.assertTrue(search(self.root, 'cyan', project='blue')['hits'])
        path = self.root / record.citation()
        value = json.loads(path.read_bytes())
        value['expires'] = '2001-01-01T00:00:00Z'
        path.write_text(json.dumps(value), encoding='utf-8')
        for query in ('violet', 'cyan'):
            self.assertFalse(search(self.root, query, project='blue')['hits'])
        self.assertTrue(search(self.root, 'violet')['hits'])
        self.assertRaises(StorageError, self.put, expected=1, expires='2001-01-01T00:00:00Z')
        self.assertRaises(ValueError, self.put, expected=1, expires='2099-01-01')

    def test_reject_invalid_identifiers(self):
        for key in ('../abc', 'x:y', 'A', '', 'k/a', 'foo.md'):
            self.assertRaises(StorageError, self.store.get, key)
            self.assertRaises(StorageError, Memory, self.root, key)

    def test_duplicate_fields_and_corruption_fail_closed(self):
        _, rec = self.put()
        path = self.root / rec.citation()
        for body in ('{"key":"a","key":"b"}', 'null', '[]', 'broken'):
            path.write_text(body, encoding='utf-8')
            self.assertRaises(ValueError, self.put, 'new', expected=1)
            self.assertEqual(path.read_text(encoding='utf-8'), body)

    def test_notes_do_not_read_unrelated_areas(self):
        for folder in ('rules', 'identity', 'handoff/active', 'hosts', 'memory/agent', 'messages/inbox',
                       'memory/shared/.local', 'memory/shared/private', 'log/daily', 'memory/shared/archive'):
            self.note(folder + '/entry.md', 'hidden-canary')
        self.note('memory/shared/INDEX.md', 'hidden-canary')
        self.note('memory/shared/ok.md', 'visible')
        self.assertFalse(search(self.root, 'canary')['hits'])
        self.assertTrue(search(self.root, 'visible')['hits'])
        self.assertFalse(search(self.root, 'visible', facts_only=True)['hits'])

    def test_symlinks_are_not_read(self):
        source = self.note('handoff/active/x.md', 'never included')
        visible = self.root / 'memory/shared'
        visible.mkdir(parents=True)
        try:
            (visible / 'x.md').symlink_to(source)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertRaises(StorageError, search, self.root, 'never')

    def test_alias_normalization_explain_and_dedup(self):
        self.put('Check the package.', aliases=['出货验收', 'QA'])
        self.note('memory/shared/a.md', 'Check the package.')
        for text in ('验收', 'ＱＡ', 'package'):
            report = search(self.root, text, explain=True)
            self.assertEqual(len(report['hits']), 1)
            self.assertIn('why', report['hits'][0])
            self.assertEqual(report, search(self.root, text, explain=True))

    def test_unicode_budget_and_tiny_citations(self):
        self.put('文档' * 900 + '中文检索' + '说明' * 500)
        for budget in (256, 270, 400, 1200, 4800):
            report = search(self.root, '中文检索', budget=budget)
            self.assertLessEqual(len(compact(report).encode('utf-8')), budget)
            self.assertTrue(report['truncated'])
            if report['hits']:
                self.assertIn('检索', report['hits'][0]['text'])
        self.assertRaises(ValueError, search, self.root, 'query', limit=True)

    def test_notes_rank_before_cutoff(self):
        for i in range(35):
            self.note(f'memory/shared/a{i}.md', f'provisional release {i}')
        self.note('memory/shared/z.md', '# Project Falcon\n\nRelease verification\nrequires signatures.')
        first = search(self.root, 'Falcon release', limit=1)['hits'][0]
        self.assertEqual(first['line'], 3)
        self.assertEqual(first['path'], 'memory/shared/z.md')


class HookTests(Base):
    def setup_host(self, adapter='claude'):
        rel, _ = turns.NATIVE[adapter]
        target = self.home / rel
        target.parent.mkdir(exist_ok=True)
        initial = {'theme': 'dark', 'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'keep'}]}]}}
        target.write_text(json.dumps(initial), encoding='utf-8')
        response = self.cmd('register', 'test', 'platform-managed', 'readonly', '--adapter', adapter)
        self.assertFalse(response['confirmed'])
        self.assertEqual(json.loads(target.read_bytes()), initial)
        return target, initial

    def enable(self):
        plan = self.cmd('hooks', 'plan', 'test')
        self.cmd('hooks', 'enable', 'test', '--confirm', plan['confirm'])
        return plan

    def event(self, plan, index, sid='session-a', tid='turn-a', *, code=0):
        event = {'session_id': sid, 'hook_event_name': plan['events'][index],
                 'prompt': 'not-for-disk', 'transcript_path': 'not-for-disk'}
        if tid is not None:
            event['turn_id'] = tid
        # Run only the known CLI in a temporary home, never an arbitrary settings command.
        args = shlex.split(plan['command'])
        self.assertEqual(Path(args[4]).resolve(), CLI)
        self.assertEqual(args[1:4], ['-E', '-s', '-B'])
        self.assertEqual(args[5:8], ['hooks', 'event', 'test'])
        self.assertEqual(Path(args[0]).resolve(), Path(sys.executable).resolve())
        proc = subprocess.run(args, input=json.dumps(event), cwd=self.home, env=self.env,
                              capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads(proc.stdout)

    def test_native_pairs_and_remove(self):
        for adapter in turns.NATIVE:
            with self.subTest(adapter=adapter):
                path, original = self.setup_host(adapter)
                plan = self.enable()
                self.assertFalse(self.cmd('hooks', 'status', 'test')['confirmed'])
                self.assertFalse(self.cmd('hooks', 'plan', 'test')['change'])
                self.assertIn('hookSpecificOutput', self.event(plan, 0))
                self.assertEqual(self.event(plan, 1), {})
                self.assertTrue(self.cmd('hooks', 'status', 'test')['confirmed'])
                self.assertEqual(self.event(plan, 0, tid='two'), {})
                self.event(plan, 1, tid='two')
                self.assertEqual(self.cmd('hooks', 'status', 'test')['receipts']['paired'], 2)
                remove = self.cmd('hooks', 'plan', 'test', '--remove')
                self.cmd('hooks', 'disable', 'test', '--confirm', remove['confirm'])
                self.assertEqual(json.loads(path.read_bytes()), original)
                self.assertFalse(self.cmd('hooks', 'status', 'test')['confirmed'])
        for file in self.root.rglob('*.json'):
            self.assertNotIn(b'not-for-disk', file.read_bytes())
            self.assertNotIn(b'session-a', file.read_bytes())

    def test_settings_drift_and_host_disablement(self):
        path, orig = self.setup_host()
        plan = self.cmd('hooks', 'plan', 'test')
        orig['disableAllHooks'] = True
        path.write_text(json.dumps(orig), encoding='utf-8')
        result = self.cmd('hooks', 'enable', 'test', '--confirm', plan['confirm'], code=1)
        self.assertEqual(result['error'], 'stale_plan')
        other = self.cmd('hooks', 'plan', 'test')
        self.cmd('hooks', 'enable', 'test', '--confirm', other['confirm'], code=1)
        self.assertEqual(json.loads(path.read_bytes()), orig)

    def test_no_overwrite_on_bad_json(self):
        path, _ = self.setup_host()
        for bad in ('{"hooks":[],"hooks":{}}', 'invalid', '{"hooks":{"Stop":"broken"}}', '{"x":1e999}'):
            path.write_text(bad, encoding='utf-8')
            self.cmd('hooks', 'plan', 'test', code=1)
            self.assertEqual(path.read_text(), bad)

    def test_repeated_overlapping_and_missed_events(self):
        self.setup_host()
        plan = self.enable()
        self.event(plan, 0)
        self.event(plan, 0)
        self.event(plan, 1, sid='session-b')
        self.event(plan, 1, tid='other')
        status = self.cmd('hooks', 'status', 'test')
        self.assertEqual(status['pending'], 1)
        self.assertEqual(status['receipts']['paired'], 0)
        self.assertFalse(status['confirmed'])
        self.assertIn('Previous stop missing', str(self.event(plan, 0, tid='new')))
        self.event(plan, 1, tid='new')
        self.event(plan, 1, tid='new')
        status = self.cmd('hooks', 'status', 'test')
        self.assertEqual(status['receipts']['paired'], 1)
        self.assertEqual(status['receipts']['gaps'], 3)
        self.event(plan, 0, tid=None)
        self.event(plan, 1, tid=None)
        status = self.cmd('hooks', 'status', 'test')
        self.assertEqual(status['receipts']['inferred'], 1)
        self.assertFalse(status['confirmed'])

    def test_bounded_markers(self):
        for i in range(80):
            turns.observe(ag, self.root, 'demo', 'test', 'rules', 'before', str(i), 'tid', native=False)
        path = turns._state_path(self.root, 'demo', 'test', 'rules')
        self.assertEqual(len(json.loads(path.read_bytes())['sessions']), 64)

    def test_rule_calls_and_core_change(self):
        response = self.cmd('register', 'other', 'platform-managed', 'readonly')
        self.assertIn('ag turn after', response['instruction'])
        for tid, expected in [('1', True), ('2', False), ('3', True)]:
            if tid == '3':
                self.note('rules/universal.md', 'changed')
            args = ['other', '--session', 'x', '--turn', tid]
            self.assertEqual(self.cmd('turn', 'before', *args)['load_core'], expected)
            self.cmd('turn', 'after', *args)
        status = self.cmd('hooks', 'status', 'other')
        self.assertFalse(status['confirmed'])
        self.assertEqual(status['receipts']['manual'], 3)
        self.cmd('hooks', 'status', 'other', env=dict(self.env, AG_HOST_ID='different'), code=1)


class ProtocolTests(Base):
    def test_stdio_protocol_and_fixed_scope(self):
        self.put()
        self.note('memory/shared/x.md', 'never-expose')
        msgs = [('tools/list', {}), ('initialize', {'protocolVersion': 'next', 'capabilities': {},
                 'clientInfo': {'name': 'test', 'version': '1'}}), ('notifications/initialized', {}),
                ('tools/list', {}), ('tools/call', {'name': 'guild_recall', 'arguments': {'query': 'violet'}}),
                ('tools/call', {'name': 'guild_get', 'arguments': {'key': 'tone'}}),
                ('tools/call', {'name': 'guild_recall', 'arguments': {'query': 'never-expose'}}),
                ('tools/call', {'name': 'guild_recall', 'arguments': {'query': 'x', 'project': 'other'}}),
                ('tools/call', {'name': 'guild_delete'}), ('ping', {})]
        lines = ['{']
        for i, (name, params) in enumerate(msgs):
            msg = {'jsonrpc': '2.0', 'method': name, 'params': params}
            if i != 2:
                msg['id'] = i
            lines.append(json.dumps(msg))
        output = self.call('mcp', data='\n'.join(lines) + '\n')
        result = {item['id']: item for item in map(json.loads, output.splitlines())}
        self.assertEqual(result[None]['error']['code'], -32700)
        self.assertEqual(result[0]['error']['code'], -32002)
        self.assertEqual(result[1]['result']['protocolVersion'], '2025-06-18')
        self.assertNotIn(2, result)
        self.assertEqual(len(result[3]['result']['tools']), 2)
        self.assertEqual(result[4]['result']['structuredContent']['hits'][0]['text'], 'violet')
        self.assertEqual(result[5]['result']['structuredContent']['text'], 'violet')
        self.assertNotIn('never-expose', output)
        self.assertIn('error', result[7])
        self.assertIn('error', result[8])
        self.assertEqual(result[9]['result'], {})

    def test_read_limit(self):
        server = Server(self.root)
        for _ in range(120):
            server.invoke('guild_get', {'key': 'absent'})
        self.assertEqual(server.invoke('guild_get', {'key': 'absent'})['structuredContent']['error'], 'rate_limited')

    def test_brief_checks_owner_and_revision(self):
        common = ['--agent', 'alice', '--session', 'one']
        context = '# Goal\nExample\n# Implementation\n' + 'x' * 500 + '\n# 下一步\nCheck quality.'
        item = self.cmd('task', 'create', *common, '--title', 'demo', '--project', 'example', data=context)
        tid = item['task']['task_id']
        self.cmd('task', 'resume', '--agent', 'bob', '--session', 'two', '--id', tid, '--brief', code=1)
        out = self.cmd('task', 'resume', *common, '--id', tid, '--brief', '--budget', '150')
        self.assertNotIn('context', out)
        self.assertIn('Check quality', str(out['brief']['sections']['next']))
        self.assertTrue(out['brief']['truncated'])
        self.assertLessEqual(out['brief']['characters'], 150)
        self.assertEqual(self.cmd('task', 'resume', *common, '--id', tid)['context'], context)
        self.assertTrue(summarize('plain', 100)['missing'])

    def test_packaged_install_is_reproducible_and_complete(self):
        from package_skill import archive
        from io import BytesIO
        data = archive()
        self.assertEqual(data, archive())
        with zipfile.ZipFile(BytesIO(data)) as package:
            self.assertFalse(any('/test_' in x or x.endswith('.pyc') for x in package.namelist()))
            self.assertLessEqual(len(package.read('agent-guild/SKILL.md')), 2560)
        with patch.object(ag, 'CENTRAL', self.root):
            pkg, version = ag._extract_verified_release(data, self.home / 'stage', '5.0.0')
        self.assertEqual(version, '5.0')
        self.call('init', 'demo', cli=pkg / 'scripts/ag.py')
        installed = self.root / 'skills/agent-guild'
        self.assertFalse((installed / '.git').exists())
        self.assertEqual(self.call('--version', cli=installed / 'scripts/ag.py').strip(), '5.0.0')
        receipt = self.cmd('memory', 'put', 'tone', '--source', 'sample', '--agent', 'a',
                           data='blue', cli=installed / 'scripts/ag.py')
        self.assertEqual(receipt['revision'], 1)
        self.assertIn('blue', self.call('recall', 'blue', cli=installed / 'scripts/ag.py'))

    def test_source_install_omits_repository(self):
        self.call('init', 'demo')
        target = self.root / 'skills/agent-guild'
        self.assertFalse((target / '.git').exists())
        self.assertFalse((target / 'scripts/test_v5.py').exists())
        for rel in json.loads((target / 'manifest.json').read_bytes())['scripts'].values():
            self.assertTrue((target / rel).is_file())
        self.call('init', 'demo')
        self.call('doctor')

    def test_no_partial_record_on_interruption(self):
        _, record = self.put()
        with patch.object(ag, 'atomic_write_json', side_effect=OSError('interrupted')):
            self.assertRaises(OSError, self.put, 'blue', expected=1)
        self.assertEqual(self.store.get('tone'), record)


if __name__ == '__main__':
    unittest.main()
