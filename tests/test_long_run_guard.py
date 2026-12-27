from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
COMMANDS = {harness: json.loads((REPO / 'settings' / source).read_text())['hooks']['Stop']['$entries'][0]['hooks'][0]
            ['command'] for harness, source in (('claude', 'claude.json'), ('codex', 'codex-hooks.json'))}
COMMAND = COMMANDS['claude']
ANTIGRAVITY_COMMAND = json.loads((REPO / 'settings/antigravity-hooks.json').read_text())[
    'astack-long-run-guard']['Stop'][0]['command']
RUN_STATE = REPO / 'hooks/long-run-guard/run_state.py'
# Codex parses Stop output strictly: it rejects keys outside stop.command.output in codex-cli 0.179.0.
CODEX_STOP_KEYS = {'continue', 'decision', 'reason', 'stopReason', 'suppressOutput', 'systemMessage'}
HEADER = 'id\ttrack\tstate\tbranch\tpr\tsha\tbrief\tagent\n'
FULL_SEND = ('<command-message>full-send</command-message>\n<command-name>/full-send</command-name>\n'
             '<command-args>the plan</command-args>')
OPEN_GATE = '# Gates\n\n## G1\n\n- Status: open\n- Question: Ship?\n'


class FullSendGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        for hooks in ('.claude/hooks', '.agents/hooks', '.gemini/config/hooks'):
            shutil.copytree(REPO / 'hooks/long-run-guard', self.home / hooks / 'long-run-guard',
                            ignore=shutil.ignore_patterns('__pycache__'))
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                                   'ASTACK_CACHE_DIR')}
        self.env.update(HOME=str(self.home), PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ['PATH'])
        self.store = self.make_store('program', ('api', 'done'), ('ui', 'pending'))
        self.entries = []
        self.add('user', FULL_SEND)
        self.say('Store: `{}/assumed-decisions.md`'.format(self.store))

    def make_store(self, name, *units):
        store = self.root / 'project/.scratch' / name
        store.mkdir(parents=True)
        self.units(store, *units)
        return store

    def units(self, store, *rows):
        (store / 'units.tsv').write_text(HEADER + ''.join('{}\tmain\t{}\t\t\t\t\t\n'.format(*row) for row in rows))

    def add(self, kind, content, parent='last', **extra):
        uuid = 'u{}'.format(len(self.entries))
        if parent == 'last':
            parent = self.entries[-1]['uuid'] if self.entries else None
        self.entries.append({'type': kind, 'uuid': uuid, 'parentUuid': parent, 'isSidechain': False,
                             'message': {'role': kind, 'content': content}, **extra})
        return uuid

    def say(self, text, parent='last'):
        return self.add('assistant', [{'type': 'text', 'text': text}], parent=parent)

    def stop(self, **event):
        path = self.root / 'session.jsonl'
        path.write_text(''.join(json.dumps(entry) + '\n' for entry in self.entries))
        payload = {'session_id': 's', 'transcript_path': str(path), 'hook_event_name': 'Stop',
                   'stop_hook_active': False, 'background_tasks': [], 'session_crons': [], **event}
        result = subprocess.run(['sh', '-c', COMMAND], input=json.dumps(payload), capture_output=True, text=True,
                                env=self.env, timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        if not result.stdout:
            return None
        output = json.loads(result.stdout)
        self.assertEqual(output['decision'], 'block')
        return output['reason']

    def test_blocks_each_idle_turn_end_once(self):
        self.units(self.store, ('api', 'done'), ('ui', 'pending'), ('db', 'merge-ready'))
        (self.store / 'gates.md').write_text(OPEN_GATE + '\n## G2\n\n- Status: resolved\n- Question: Name?\n'
                                                         '- Answer: ui\n')
        reason = self.stop()
        self.assertIn(str(self.store), reason)
        self.assertIn('ui (pending), db (merge-ready)', reason)
        self.assertIn('G1', reason)
        self.assertNotIn('G2', reason)
        self.assertIsNone(self.stop(stop_hook_active=True))
        self.add('user', 'status?')
        self.say('Nothing is running.')
        self.assertIn('ui (pending), db (merge-ready)', self.stop())

    def test_work_that_will_wake_the_session_lets_the_turn_end(self):
        task = {'id': 'b1', 'type': 'shell', 'status': 'running', 'description': 'tests'}
        cron = {'id': 'c1', 'schedule': '*/5 * * * *', 'recurring': True, 'prompt': 'check'}
        self.assertIsNone(self.stop(background_tasks=[task]))
        self.assertIsNone(self.stop(session_crons=[cron]))
        self.units(self.store, ('api', 'running'), ('ui', 'pending'))
        self.assertIsNone(self.stop())
        self.units(self.store, ('api', 'done'), ('ui', 'needs-verify'))
        self.assertIn('ui (needs-verify)', self.stop())

    def test_blocked_units_wait_only_while_a_gate_is_open(self):
        self.units(self.store, ('api', 'done'), ('ui', 'abandoned'), ('db', 'blocked'), ('ops', 'zombie-reconciled'))
        (self.store / 'gates.md').write_text(OPEN_GATE)
        self.assertIsNone(self.stop())
        (self.store / 'gates.md').write_text(OPEN_GATE.replace('open', 'resolved') + '- Answer: yes\n')
        self.assertIn('db (blocked)', self.stop())

    def test_a_dispatch_pause_lets_the_turn_end_until_it_is_released(self):
        orders = '1. Use the plan.\n2. Dispatch paused: the user is away. Release when they return.\n'
        (self.store / 'preferences.md').write_text(orders)
        self.assertIsNone(self.stop())
        (self.store / 'preferences.md').write_text(orders + '3. Dispatch resumed: the user returned.\n')
        self.assertIn('ui (pending)', self.stop())

    def test_only_a_full_send_command_on_the_active_history_counts(self):
        self.entries[0]['message']['content'] = 'Why did ' + FULL_SEND + ' stop?'
        self.assertIsNone(self.stop())
        self.entries[0]['message']['content'] = [{'type': 'tool_result', 'tool_use_id': 't1', 'content': FULL_SEND}]
        self.assertIsNone(self.stop())
        self.entries[0]['message']['content'] = FULL_SEND
        self.entries[0]['isSidechain'] = True
        self.assertIsNone(self.stop())
        self.entries[0]['isSidechain'] = False
        self.entries.insert(0, ['uuid', FULL_SEND])
        self.assertIn('ui (pending)', self.stop())
        del self.entries[0]
        start = self.say('Ready.', parent=None)
        self.entries[0]['parentUuid'] = start
        self.add('user', 'Never mind; write the docs instead.', parent=start)
        self.assertIsNone(self.stop())

    def test_history_a_broken_resume_dropped_still_counts(self):
        self.add('user', 'Continue.', parent='never-written')
        self.say('Nothing is running.')
        self.assertIn('ui (pending)', self.stop())

    def test_file_snapshots_are_not_part_of_the_history(self):
        snapshot = {'type': 'system', 'subtype': 'file_snapshot', 'parentUuid': None, 'isSidechain': False}
        self.entries.append(dict(snapshot, uuid='before-break'))
        self.add('user', 'Continue.', parent='never-written')
        self.say('Nothing is running.')
        self.entries.append(dict(snapshot, uuid='newest'))
        self.assertIn('ui (pending)', self.stop())

    def test_the_store_is_the_first_one_the_coordinator_names_after_the_command(self):
        earlier = self.make_store('earlier', ('old', 'pending'))
        spaced = self.make_store('my program', ('new', 'pending'))
        named = self.entries[1]['message']['content'][0]
        named['text'] = 'Store: `{}/assumed-decisions.md`. Earlier: {}/assumed-decisions.md'.format(spaced, earlier)
        self.entries.insert(0, {'type': 'assistant', 'uuid': 'before', 'parentUuid': None, 'isSidechain': False,
                                'message': {'role': 'assistant', 'content': [
                                    {'type': 'text', 'text': '{}/assumed-decisions.md'.format(earlier)}]}})
        self.entries[1]['parentUuid'] = 'before'
        self.add('user', [{'type': 'tool_result', 'tool_use_id': 't1',
                           'content': '{}/assumed-decisions.md'.format(self.store)}])
        self.say('Later I may also read {}/assumed-decisions.md.'.format(self.store))
        self.assertIn('new (pending)', self.stop())
        named['text'] = 'Store: {}/assumed-decisions.md. Earlier: `{}/assumed-decisions.md`'.format(self.store, earlier)
        self.assertIn('ui (pending)', self.stop())
        named['text'] = 'Store: {}/assumed-decisions.md.'.format(self.root / 'project/.scratch/single')
        self.assertIsNone(self.stop())



class RunStateGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / 'home'
        for hooks in ('.claude/hooks', '.agents/hooks', '.gemini/config/hooks'):
            shutil.copytree(REPO / 'hooks/long-run-guard', self.home / hooks / 'long-run-guard',
                            ignore=shutil.ignore_patterns('__pycache__'))
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                                   'ASTACK_CACHE_DIR')}
        self.env.update(HOME=str(self.home), PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ['PATH'])
        self.transcript = self.root / 'empty.jsonl'
        self.transcript.write_text('')

    def run_state(self, *arguments, session='s1', variable='CLAUDE_CODE_SESSION_ID', success=True, **extra):
        env = dict(self.env, **extra)
        if session:
            env[variable] = session
        result = subprocess.run([sys.executable, str(RUN_STATE), *arguments], env=env, cwd=str(self.root),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def init(self, name, mode='hillclimb', *arguments, session='s1'):
        store = self.root / 'project/.scratch' / name
        self.run_state('init', '--store', str(store), '--mode', mode, *arguments, session=session)
        return store / 'run-state.json'

    def stop(self, harness='claude', session='s1', transcript=None, **event):
        common = {'session_id': session, 'transcript_path': str(transcript or self.transcript),
                  'hook_event_name': 'Stop', 'stop_hook_active': False}
        if harness == 'claude':
            payload = dict(common, background_tasks=[], session_crons=[])
        else:
            payload = dict(common, cwd=str(self.root), model='gpt', permission_mode='default',
                           last_assistant_message=None, turn_id='t1')
        payload.update(event)
        result = subprocess.run(['sh', '-c', COMMANDS[harness]], input=json.dumps(payload), capture_output=True,
                                text=True, env=self.env, cwd=str(self.root), timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        if not result.stdout:
            return None
        output = json.loads(result.stdout)
        self.assertEqual(set(output), {'decision', 'reason'})
        self.assertLessEqual(set(output), CODEX_STOP_KEYS)
        self.assertEqual(output['decision'], 'block')
        self.assertIsInstance(output['reason'], str)
        return output['reason']

    def antigravity_stop(self, session='c1', **event):
        payload = {'executionNum': 1, 'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'conversationId': session,
                   'transcriptPath': str(self.transcript), 'hookEventName': 'Stop', 'cwd': str(self.root), **event}
        result = subprocess.run(['sh', '-c', ANTIGRAVITY_COMMAND], input=json.dumps(payload), capture_output=True,
                                text=True, env=self.env, cwd=str(self.root), timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def test_antigravity_continues_an_idle_active_run_that_its_conversation_registered(self):
        store = self.root / 'project/.scratch/run'
        self.run_state('init', '--store', str(store), '--mode', 'orchestrate', '--unit', 'ui=pending', session='c1',
                       variable='ANTIGRAVITY_CONVERSATION_ID')
        output = self.antigravity_stop()
        self.assertEqual((set(output), output['decision']), ({'decision', 'reason'}, 'continue'))
        self.assertIn('ui (pending)', output['reason'])
        self.assertIn(str(self.home / '.gemini/config/hooks/long-run-guard/run_state.py'), output['reason'])
        for event in ({'continuationActive': True}, {'fullyIdle': False}, {'terminationReason': 'USER_CANCELED'},
                      {'terminationReason': 'ERROR'}, {'terminationReason': 'MAX_INVOCATIONS'}, {'session': 'c2'}):
            with self.subTest(event):
                self.assertEqual(self.antigravity_stop(**event), {})
        self.run_state('finish', '--store', str(store), session='c1', variable='ANTIGRAVITY_CONVERSATION_ID')
        self.assertEqual(self.antigravity_stop(), {})

    def test_antigravity_run_without_a_session_id_needs_registration(self):
        state = self.init('run', session=None)
        transcript = self.claude_transcript(('assistant', 'State: `{}`'.format(state)))
        self.assertIsNotNone(self.stop(session='c1', transcript=transcript))
        transcript.write_text(json.dumps({'step_index': 1, 'source': 'MODEL', 'type': 'GENERIC', 'status': 'DONE',
                                          'content': 'State: `{}`'.format(state)}) + '\n')
        self.assertEqual(self.antigravity_stop(transcriptPath=str(transcript)), {})
        self.run_state('update', '--store', str(state.parent), '--session-id', 'c1', session=None)
        self.assertEqual(self.antigravity_stop()['decision'], 'continue')

    def claude_transcript(self, *messages):
        entries, parent = [], None
        for number, (kind, content) in enumerate(messages):
            if kind == 'assistant':
                content = [{'type': 'text', 'text': content}]
            entries.append({'type': kind, 'uuid': 'u{}'.format(number), 'parentUuid': parent, 'isSidechain': False,
                            'message': {'role': kind, 'content': content}})
            parent = 'u{}'.format(number)
        path = self.root / 'claude.jsonl'
        path.write_text(''.join(json.dumps(entry) + '\n' for entry in entries))
        return path

    def codex_rollout(self, *messages):
        lines = [{'type': 'session_meta', 'payload': {'id': 'thread', 'cwd': str(self.root)}}]
        for role, text in messages:
            kind = 'output_text' if role == 'assistant' else 'input_text'
            lines.append({'type': 'response_item',
                          'payload': {'type': 'message', 'role': role, 'content': [{'type': kind, 'text': text}]}})
            lines.append({'type': 'event_msg', 'payload': {'type': 'token_count'}})
        path = self.root / 'rollout.jsonl'
        path.write_text(''.join(json.dumps(line) + '\n' for line in lines))
        return path

    def test_an_active_run_blocks_each_mode_in_both_harnesses_until_its_status_lets_the_turn_end(self):
        for mode in ('full-send', 'orchestrate', 'hillclimb', 'hillclimb-council'):
            with self.subTest(mode=mode):
                state = self.init(mode, mode, '--predicate', 'p95 under 200 ms', session=mode)
                for harness in ('claude', 'codex'):
                    reason = self.stop(harness, session=mode)
                    for text in (mode + ' run', str(state), 'p95 under 200 ms', 'hooks/long-run-guard/run_state.py'):
                        self.assertIn(text, reason.replace(str(self.home), ''))
                for status in ('waiting_gate', 'paused'):
                    self.run_state('update', '--status', status, session=mode)
                    self.assertIsNone(self.stop('claude', session=mode))
                    self.assertIsNone(self.stop('codex', session=mode))
                self.run_state('update', '--status', 'active', session=mode)
                self.assertIsNotNone(self.stop('codex', session=mode))
                self.run_state('finish', session=mode)
                self.assertIsNone(self.stop('claude', session=mode))
                self.assertIsNone(self.stop('codex', session=mode))
                self.assertEqual(json.loads(state.read_text())['status'], 'done')

    def test_a_second_stop_and_claude_background_work_let_the_turn_end(self):
        self.init('run')
        self.assertIsNone(self.stop('claude', stop_hook_active=True))
        self.assertIsNone(self.stop('codex', stop_hook_active=True))
        self.assertIsNone(self.stop('claude', background_tasks=[{'id': 'b1', 'status': 'running'}]))
        self.assertIsNone(self.stop('claude', session_crons=[{'id': 'c1'}]))
        self.assertIsNotNone(self.stop('claude'))

    def test_a_running_unit_lets_the_turn_end_and_unfinished_units_are_named(self):
        self.init('program', 'orchestrate', '--unit', 'api=done', '--unit', 'ui=pending',
                  '--pr', 'https://github.com/o/r/pull/1', '--merge-authorized')
        reason = self.stop('codex')
        self.assertIn('Unfinished units: ui (pending).', reason)
        self.assertIn('PR: https://github.com/o/r/pull/1. Merging is authorized.', reason)
        self.run_state('update', '--unit', 'reviewer=running')
        self.assertIsNone(self.stop('codex'))
        self.run_state('update', '--unit', 'reviewer=done', '--unit', 'ui=abandoned', '--no-merge-authorized')
        reason = self.stop('claude')
        self.assertIn('Unfinished units: none recorded.', reason)
        self.assertIn('Merging is not authorized.', reason)

    def test_running_units_get_a_start_time_and_only_requested_units_get_a_deadline(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        path = self.init('program', 'orchestrate', '--unit', 'api=running', '--worker', 'thread-1',
                         '--unit-pr', 'https://github.com/o/r/pull/1', '--stuck-after', '30m')
        api, = json.loads(path.read_text())['units']
        start = datetime.fromisoformat(api['started_at'].replace('Z', '+00:00'))
        self.assertLessEqual(before, start)
        self.assertLessEqual(start, datetime.now(timezone.utc))
        self.assertEqual((api['worker'], api['pr']), ('thread-1', 'https://github.com/o/r/pull/1'))
        self.assertEqual(datetime.fromisoformat(api['stuck_after'].replace('Z', '+00:00')), start + timedelta(minutes=30))
        self.assertIsNone(self.stop())
        self.run_state('update', '--unit', 'ui=running', '--unit', 'db=running', '--unit', 'ops=pending',
                       '--stuck-after', '1h')
        same_api, ui, db, ops = json.loads(path.read_text())['units']
        self.assertEqual(api, same_api)
        self.assertEqual(ui['stuck_after'], db['stuck_after'])
        self.assertEqual(ops, {'id': 'ops', 'state': 'pending'})
        self.run_state('update', '--unit', 'api=blocked')
        blocked = json.loads(path.read_text())['units'][0]
        self.assertNotIn('stuck_after', blocked)
        self.assertEqual(blocked['pr'], api['pr'])

    def test_overdue_workers_block_once_despite_other_workers_and_wakeups(self):
        expired = '2000-01-01T00:00:00Z'
        path = self.init('program', 'orchestrate', '--unit', 'api=running', '--worker', 'thread-1',
                         '--stuck-after', expired)
        self.run_state('update', '--unit', 'db=running', '--stuck-after', '0s')
        self.run_state('update', '--unit', 'healthy=running', '--stuck-after', '2100-01-01T00:00:00Z')
        reason = self.stop(session_crons=[{'id': 'c'}], background_tasks=[{'id': 'b'}])
        for text in ('overdue', 'api', 'thread-1', expired, 'db', 'pushed branches', 'pr.py status', 'reports/',
                     'stuck_after', 'fresh worktree'):
            self.assertIn(text, reason)
        self.assertNotIn('healthy', reason)
        self.assertIsNone(self.stop(stop_hook_active=True))
        self.assertEqual(self.antigravity_stop(session='s1')['decision'], 'continue')
        self.assertEqual(self.antigravity_stop(session='s1', continuationActive=True), {})
        self.assertEqual(self.antigravity_stop(session='s1', terminationReason='USER_CANCELED'), {})
        self.run_state('update', '--status', 'paused')
        self.assertIsNone(self.stop())
        self.run_state('update', '--status', 'active', '--unit', 'db=merge-ready')
        rollout = self.codex_rollout(('assistant', 'Run state: {}'.format(path)))
        reminder = self.stop('codex', session='other', transcript=rollout)
        self.assertIn('thread-1', reminder)
        self.assertIn('update --state ', reminder)
        self.assertIn(str(path), reminder)
        self.run_state('update', '--unit', 'api=running', '--stuck-after', '90s')
        self.assertIsNone(self.stop())

    def let_time_pass(self, path, **duration):
        def earlier(value):
            if isinstance(value, dict):
                return {key: earlier(item) for key, item in value.items()}
            if isinstance(value, list):
                return [earlier(item) for item in value]
            try:
                then = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
            except (TypeError, ValueError):
                return value
            return (then - timedelta(**duration)).strftime('%Y-%m-%dT%H:%M:%SZ')
        path.write_text(json.dumps(earlier(json.loads(path.read_text()))))

    def test_waiting_for_the_user_does_not_use_up_a_running_units_deadline(self):
        path = self.init('program', 'orchestrate', '--unit', 'api=running', '--stuck-after', '30m')
        self.let_time_pass(path, minutes=10)
        self.run_state('update', '--status', 'waiting_gate')
        self.let_time_pass(path, hours=4)
        self.run_state('update', '--unit', 'late=running', '--stuck-after', '5m')
        self.let_time_pass(path, hours=1)
        self.run_state('update', '--status', 'paused')
        self.let_time_pass(path, hours=2)
        self.assertIsNone(self.stop())
        self.run_state('update', '--status', 'active')
        self.assertIsNone(self.stop())
        self.let_time_pass(path, minutes=6)
        reason = self.stop()
        self.assertIn('late', reason)
        self.assertNotIn('api', reason)
        self.run_state('update', '--unit', 'late=done')
        self.run_state('update', '--status', 'paused')
        self.let_time_pass(path, hours=3)
        self.run_state('update', '--status', 'active')
        self.let_time_pass(path, minutes=13)
        self.assertIsNone(self.stop())
        self.let_time_pass(path, minutes=2)
        self.assertIn('api', self.stop())

    def test_only_waiting_extends_a_deadline(self):
        path = self.init('program', 'orchestrate', '--unit', 'late=running', '--stuck-after', '5m')
        self.run_state('update', '--unit', 'reset=running', '--unit', 'far=running',
                       '--stuck-after', '9999-12-31T23:59:59Z')
        self.let_time_pass(path, minutes=6)
        for status in ('waiting_gate', 'paused'):
            with self.subTest(status):
                self.run_state('update', '--status', status)
                self.let_time_pass(path, hours=4)
                self.run_state('update', '--status', 'active', '--unit', 'reset=running', '--stuck-after', '20m')
                reason = self.stop()
                self.assertIn('late', reason)
                self.assertNotIn('reset', reason)
                self.let_time_pass(path, minutes=21)
                self.run_state('update', '--next-iteration')
                self.assertIn('reset', self.stop())

    def test_legacy_units_still_run_and_replacing_a_worker_clears_expired_deadline(self):
        path = self.init('run')
        state = json.loads(path.read_text())
        state['units'] = [{'id': 'api', 'state': 'running', 'worker': 'worker-1',
                           'stuck_after': '2000-01-01T00:00:00Z'}]
        path.write_text(json.dumps(state))
        self.assertIn('overdue', self.stop())
        self.run_state('update', '--unit', 'api=running', '--worker', 'worker-2')
        unit, = json.loads(self.run_state('status').stdout)['units']
        self.assertEqual(unit['worker'], 'worker-2')
        self.assertIn('started_at', unit)
        self.assertNotIn('stuck_after', unit)
        self.assertIsNone(self.stop())
        self.run_state('update', '--unit', 'api=done')
        self.assertIn('Unfinished units: none recorded', self.stop())

    def test_invalid_watchdog_inputs_do_not_change_the_run(self):
        path = self.init('program', 'orchestrate', '--unit', 'api=running')
        before = path.read_text()
        for args in (('--worker', 'one'), ('--unit', 'api=done', '--stuck-after', '30m'),
                     ('--unit', 'api=running', '--stuck-after', 'tomorrow'),
                     ('--unit', 'api=running', '--stuck-after', '999999999999h'),
                     ('--pr', '5'), ('--unit', 'api=running', '--unit-pr', '#5'),
                     ('--unit', 'api=running', '--unit', 'db=pending', '--worker', 'one'),
                     ('--unit', 'api=running', '--unit', 'db=done', '--unit-pr', 'https://github.com/o/r/pull/5')):
            with self.subTest(args):
                result = self.run_state('update', *args, success=False)
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(path.read_text(), before)
        for field, bad in (('worker', ''), ('pr', 4), ('extra', 'unknown'), ('started_at', '2000-01-01T00:00:00'),
                           ('stuck_after', '2025-02-29T00:00:00Z'), ('stuck_after', '2025-01-01T12:00:00+04:00')):
            with self.subTest(field=field, bad=bad):
                state = json.loads(before)
                state['units'][0][field] = bad
                path.write_text(json.dumps(state))
                self.assertIn('cannot read', self.run_state('status', success=False).stderr)

    def test_only_an_explicit_no_merge_locks_the_run_and_unit_prs(self):
        cache = self.root / 'custom cache'
        self.env['ASTACK_CACHE_DIR'] = str(cache)
        index = cache / 'no-merge-prs.json'
        main = 'https://github.com/o/r/pull/5'
        other = 'https://git.example.com/x/y/pull/6'
        replaced = 'https://github.com/o/r/pull/7'
        self.assertNotEqual(
            self.run_state('init', '--store', str(self.root / 'bad'), '--mode', 'full-send',
                           '--no-merge-authorized', '--pr', '5', success=False).returncode,
            0,
        )
        path = self.init('climb', 'hillclimb', '--pr', main + '/checks', '--unit', 'api=pending',
                         '--unit-pr', 'https://Git.Example.com/X/Y/pull/6/commits/abc123?w=1#diff')
        self.assertIsNone(json.loads(path.read_text())['merge_authorized'])
        self.assertIn('Merging is not set', self.stop())
        self.assertFalse(index.exists())
        self.run_state('update', '--no-merge-authorized')
        self.assertIs(json.loads(path.read_text())['merge_authorized'], False)
        self.run_state('update', '--pr', replaced + '/changes')
        locks = json.loads(index.read_text())
        self.assertEqual(set(locks), {main, other, replaced})
        for lock in locks.values():
            self.assertEqual(lock['store'], str(path.resolve()))
            self.assertNotIn('reason', lock)
        self.run_state('update', '--merge-authorized')
        self.assertIs(json.loads(path.read_text())['merge_authorized'], True)
        self.assertEqual(json.loads(index.read_text()), {})

    def test_allow_merge_unlocks_one_pr_survives_finish_and_prunes_old_locks_on_write(self):
        index = self.home / '.cache/astack/no-merge-prs.json'
        base = 'https://github.com/o/r/pull/'
        self.init('work', 'full-send', '--no-merge-authorized', '--pr', base + '1')
        self.run_state('update', '--unit', 'api=merge-ready', '--unit-pr', base + '2/commits')
        locks = json.loads(index.read_text())
        self.assertEqual(set(locks), {base + '1', base + '2'})
        locks[base + '3'] = dict(locks[base + '1'], updated_at='2000-01-01T00:00:00Z')
        index.write_text(json.dumps(locks))
        self.run_state('allow-merge', '--pr', 'https://GITHUB.com/O/R/pull/001/?q=1#discussion', session=None)
        self.assertEqual(json.loads(index.read_text()), {base + '2': locks[base + '2']})
        self.run_state('finish')
        self.assertEqual(json.loads(index.read_text()), {base + '2': locks[base + '2']})
        self.run_state('allow-merge', '--pr', base + '1', session=None)
        self.run_state('allow-merge', '--pr', '2', session=None, success=False)
        self.assertEqual(json.loads(index.read_text()), {base + '2': locks[base + '2']})

    def test_a_corrupt_index_cannot_be_overwritten_during_update_or_allow_merge(self):
        index = self.home / '.cache/astack/no-merge-prs.json'
        url = 'https://github.com/o/r/pull/5'
        self.init('work', 'full-send', '--no-merge-authorized', '--pr', url)
        index.write_text('{')
        for args in (('update', '--unit', 'api=pending'), ('allow-merge', '--pr', url)):
            with self.subTest(args):
                self.assertIn('no-merge-prs.json', self.run_state(*args, success=False).stderr)
                self.assertEqual(index.read_text(), '{')
                self.assertIn('Merging is not authorized', self.stop())

    def test_a_spent_budget_asks_for_the_result(self):
        self.init('climb', 'hillclimb', '--budget', '2')
        initial = self.stop()
        self.assertIn('Iteration 0 of a budget of 2.', initial)
        self.assertIn('start the next iteration', initial)
        self.run_state('update', '--next-iteration')
        self.run_state('update', '--next-iteration')
        reason = self.stop()
        self.assertIn('Iteration 2 of a budget of 2.', reason)
        self.assertIn('The budget is spent', reason)
        self.assertNotIn('start the next iteration', reason)

    def test_block_commands_quote_paths_with_spaces(self):
        state = self.init('my run', 'hillclimb')
        reason = self.stop('codex')
        self.assertIn("--state '{}'".format(state.resolve()), reason)

    def test_commands_find_the_run_through_the_session_registration(self):
        state = self.init('run', 'hillclimb', '--predicate', 'p')
        pointer = self.home / '.cache/astack/active-runs/s1.json'
        self.assertEqual(json.loads(pointer.read_text())['state'], str(state.resolve()))
        self.run_state('update', '--iteration', '3', '--predicate', 'q')
        status = json.loads(self.run_state('status').stdout)
        self.assertEqual({key: status[key] for key in ('mode', 'status', 'iteration', 'predicate', 'store_dir')},
                         {'mode': 'hillclimb', 'status': 'active', 'iteration': 3, 'predicate': 'q',
                          'store_dir': str(state.parent.resolve())})
        self.run_state('update', '--next-iteration', session='codex-thread', variable='CODEX_THREAD_ID',
                       success=False)
        self.run_state('update', '--next-iteration', '--store', str(state.parent), session='codex-thread',
                       variable='CODEX_THREAD_ID')
        self.run_state('update', '--next-iteration', '--session-id', 'codex-thread', session=None)
        self.assertEqual(json.loads(state.read_text())['iteration'], 5)
        self.assertIn('no session id', self.run_state('status', session=None, success=False).stderr)
        self.run_state('clear')
        self.assertFalse(pointer.exists())
        self.assertTrue(state.exists())
        self.run_state('status', success=False)
        self.assertIsNone(self.stop())
        self.run_state('status', session='codex-thread', variable='CODEX_THREAD_ID')

    def test_explicit_state_path_registers_and_clears_that_exact_file(self):
        state = self.init('run', 'hillclimb', '--predicate', 'p', session='origin')
        moved = self.root / 'elsewhere/custom-state.json'
        moved.parent.mkdir(parents=True)
        shutil.copy2(state, moved)
        updated = self.run_state('update', '--state', str(moved), '--next-iteration', session='moved-session')
        self.assertIn(str(moved.resolve()), updated.stdout)
        pointer = self.home / '.cache/astack/active-runs/moved-session.json'
        self.assertEqual(json.loads(pointer.read_text())['state'], str(moved.resolve()))
        self.assertIn(str(moved.resolve()), self.stop('codex', session='moved-session'))
        self.run_state('finish', '--state', str(moved), session='moved-session')
        self.assertFalse(pointer.exists())
        self.assertEqual(json.loads(moved.read_text())['status'], 'done')
        self.assertEqual(json.loads(state.read_text())['status'], 'active')

    def test_cache_directory_override_holds_the_registration(self):
        cache = self.root / 'cache dir'
        self.env['ASTACK_CACHE_DIR'] = str(cache)
        self.init('run')
        self.assertTrue((cache / 'active-runs/s1.json').exists())
        self.assertFalse((self.home / '.cache').exists())
        self.assertIsNotNone(self.stop())

    def test_init_refuses_to_replace_an_unfinished_run(self):
        self.init('run')
        result = self.run_state('init', '--store', str(self.root / 'project/.scratch/run'), '--mode', 'orchestrate',
                                success=False)
        self.assertIn('already holds a run that is active', result.stderr)
        self.run_state('init', '--store', str(self.root / 'project/.scratch/run'), '--mode', 'orchestrate', '--force')
        self.run_state('finish')
        self.init('run', 'full-send')
        self.assertIn('full-send run', self.stop())

    def test_invalid_input_and_unreadable_state_are_refused_and_let_the_turn_end(self):
        self.run_state('init', '--store', str(self.root / 'bad'), '--mode', 'hillclimb', '--unit', 'no-state',
                       success=False)
        state = self.init('run')
        state.write_text('{"mode": "hillclimb", "status": "active"}')
        self.assertIn('invalid', self.run_state('status', success=False).stderr)
        self.assertIsNone(self.stop())

    def test_without_a_registration_the_newest_run_state_path_the_assistant_wrote_counts(self):
        older = self.init('older', session='elsewhere')
        newer = self.init('newer', session='elsewhere')
        transcript = self.claude_transcript(('user', 'Climb.'), ('assistant', 'Run state: `{}`'.format(older)))
        self.assertIn(str(older), self.stop('claude', session='new-session', transcript=transcript))
        self.run_state('finish', '--store', str(newer.parent), session='elsewhere')
        transcript = self.claude_transcript(('user', 'Climb.'), ('assistant', 'Run state: {}'.format(older)),
                                            ('assistant', 'Next run: {}'.format(newer)))
        self.assertIsNone(self.stop('claude', session='new-session', transcript=transcript))
        newer.unlink()
        self.assertIsNone(self.stop('claude', session='new-session', transcript=transcript))
        transcript = self.claude_transcript(('user', [{'type': 'tool_result', 'tool_use_id': 't1',
                                                       'content': 'Run state: {}'.format(older)}]))
        self.assertIsNone(self.stop('claude', session='new-session', transcript=transcript))
        rollout = self.codex_rollout(('user', 'Climb.'), ('assistant', 'Run state: {}.'.format(older)))
        self.assertIn(str(older), self.stop('codex', session='new-thread', transcript=rollout))
        rollout = self.codex_rollout(('user', 'Read {}'.format(older)))
        self.assertIsNone(self.stop('codex', session='new-thread', transcript=rollout))

    def test_a_registered_run_takes_precedence_over_a_legacy_full_send_store(self):
        store = self.root / 'project/.scratch/program'
        store.mkdir(parents=True)
        (store / 'units.tsv').write_text(HEADER + 'ui\tmain\tpending\t\t\t\t\t\n')
        transcript = self.claude_transcript(('user', FULL_SEND),
                                            ('assistant', 'Store: `{}/assumed-decisions.md`'.format(store)))
        self.assertIn('ui (pending)', self.stop('claude', transcript=transcript))
        self.init('run', 'full-send')
        self.run_state('update', '--status', 'waiting_gate')
        self.assertIsNone(self.stop('claude', transcript=transcript))

    def test_codex_legacy_full_send_store_counts_only_after_the_user_names_the_skill(self):
        store = self.root / 'project/.scratch/program'
        store.mkdir(parents=True)
        (store / 'units.tsv').write_text(HEADER + 'ui\tmain\tpending\t\t\t\t\t\n')
        skill = '<skill>\n<name>full-send</name>\n<path>/skills/full-send/SKILL.md</path>\n# Full send\n</skill>'
        said = 'Store: `{}/assumed-decisions.md`'.format(store)
        rollout = self.codex_rollout(('user', '$full-send the plan'), ('user', skill), ('assistant', said))
        self.assertIn('ui (pending)', self.stop('codex', transcript=rollout))
        rollout = self.codex_rollout(('user', 'Read the full-send skill and run it.'), ('assistant', said))
        self.assertIsNone(self.stop('codex', transcript=rollout))


if __name__ == '__main__':
    unittest.main()
