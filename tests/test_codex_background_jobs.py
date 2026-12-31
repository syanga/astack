import json
from datetime import datetime
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from test_run_job import (GRANDCHILD, LEFTOVER, WRITE_PID, ZOMBIE_MEMBER, SYSTEM_PYTHON, ProcessAssertions,
                          system_python_before_3_10)


SKILLS = Path(__file__).resolve().parents[1] / 'skills'
SCRIPT = SKILLS / 'codex-background-jobs/scripts/run.py'
THREAD = '01234567-89ab-4def-8123-456789abcdef'
LARGE = 1 << 20
WAIT_FOR_RELEASE = '''import os, sys, time
deadline = time.monotonic() + 120
while not os.path.exists({!r}) and time.monotonic() < deadline:
    time.sleep(0.02)
'''
UNVERIFIABLE_CLEANUP = '''
import runpy, sys
sys.path.insert(0, sys.argv[1])
import run_job
run_job.live_members = lambda pgid: 1
run_job.GRACE_SECONDS = 0.2
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name='__main__')
'''
SHORT_QUEUE_TIMEOUT = '''
import importlib.util, sys
spec = importlib.util.spec_from_file_location('codex_bg_run', sys.argv[1])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
module.QUEUE_SECONDS = 0.3
module.run_job.GRACE_SECONDS = 0.2
sys.argv = sys.argv[1:]
sys.exit(module.main())
'''


class CodexBackgroundJobsTests(ProcessAssertions, unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        codex_py = self.bin / 'codex_impl.py'
        codex_py.write_text('''import json, os, sys
from pathlib import Path
if os.environ.get('LARGE_OUTPUT'):
    sys.stdout.buffer.write(b'o' * (1 << 20))
    sys.stderr.buffer.write(b'e' * (1 << 20))
if sys.argv[1:] == ['queue', '--help']:
    print('Usage: codex queue --thread THREAD --message MESSAGE')
    sys.exit(int(os.environ.get('PROBE_EXIT', '0')))
with Path(os.environ['QUEUE_RECORD']).open('a') as stream:
    stream.write(json.dumps(sys.argv[1:]) + '\\n')
if os.environ.get('LARGE_OUTPUT'):
    sys.exit(0)
if os.environ.get('CANCEL_QUEUE'):
    import signal, time
    os.kill(os.getppid(), getattr(signal, os.environ['CANCEL_QUEUE']))
    time.sleep(120)
if os.environ.get('INVALID_QUEUE_OUTPUT'):
    os.write(1, b'accepted \\xff\\n')
    os.write(2, b'diagnostic \\xfe\\n')
    sys.exit(0)
if os.environ.get('HANG_QUEUE'):
    import time
    print('accepted', flush=True)
    time.sleep(120)
print('accepted' if os.environ.get('QUEUE_EXIT', '0') == '0' else 'queue unavailable')
sys.exit(int(os.environ.get('QUEUE_EXIT', '0')))
''', encoding='utf-8')
        codex = self.bin / 'codex'
        codex.write_text(f'''#!/bin/sh
if [ "$1" = "queue" ] && [ "$2" = "--help" ] && [ "$#" -eq 2 ] && [ -z "$LARGE_OUTPUT" ]; then
    echo 'Usage: codex queue --thread THREAD --message MESSAGE'
    exit "${{PROBE_EXIT:-0}}"
fi
exec "{sys.executable}" -S "{codex_py}" "$@"
''', encoding='utf-8')
        codex.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        CODEX_THREAD_ID=THREAD, TMPDIR=str(self.root),
                        QUEUE_RECORD=str(self.root / 'queued.jsonl'))
        (self.root / 'codex-home').mkdir()
        self.env['CODEX_HOME'] = str(self.root / 'codex-home')

    def argv(self, code, *extra, limit=('--timeout', '5')):
        return [sys.executable, '-S', str(SCRIPT), '--label', 'fixture', *limit,
                '--', sys.executable, '-S', '-c', code, *extra]

    def run_job(self, code, *extra, limit=('--timeout', '5')):
        completed = subprocess.run(self.argv(code, *extra, limit=limit), cwd=self.root,
                                   env=self.env, capture_output=True, text=True, timeout=15)
        receipts = [json.loads(line) for line in completed.stdout.splitlines()]
        result = json.loads(Path(receipts[-1]['result']).read_text()) if receipts else None
        return completed, receipts, result

    def queued(self):
        path = self.root / 'queued.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_success_and_failure_preserve_output_and_queue_once_to_current_thread(self):
        for code in [0, 7]:
            with self.subTest(code=code):
                completed, receipts, result = self.run_job(
                    f'import sys; print("JOB_OUTPUT_91"); print("error output", file=sys.stderr); sys.exit({code})')
                self.assertEqual(completed.returncode, code, completed.stderr)
                self.assertEqual(receipts[0]['status'], 'running')
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['exit_code'], code)
                self.assertEqual(result['notification'], 'queued')
                times = [datetime.fromisoformat(result[key]) for key in
                         ('started_at', 'finished_at', 'notification_started_at',
                          'notification_finished_at')]
                self.assertTrue(all(value.utcoffset().total_seconds() == 0 for value in times))
                self.assertEqual(times, sorted(times))
                self.assertCountEqual(Path(result['log']).read_text().splitlines(),
                                      ['JOB_OUTPUT_91', 'error output'])
                queued = self.queued()
                self.assertEqual(queued[-1][:4], ['queue', '--thread', THREAD, '--message'])
                self.assertIn(f'exit code: {code}', queued[-1][4])
                self.assertIn(result['result'], queued[-1][4])
                self.assertNotIn('JOB_OUTPUT_91', queued[-1][4])
        self.assertEqual(len(self.queued()), 2)

    def test_queues_completion_under_the_system_python_before_3_10(self):
        if not system_python_before_3_10():
            self.skipTest(f'needs {SYSTEM_PYTHON} older than 3.10')
        command = [SYSTEM_PYTHON, str(SCRIPT), '--label', 'fixture', '--timeout', '5',
                   '--', sys.executable, '-c', 'print("JOB_OUTPUT_39"); raise SystemExit(7)']
        completed = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 7, completed.stderr)
        result = json.loads(completed.stdout.splitlines()[-1])
        self.assertEqual((result['status'], result['exit_code'], result['notification']), ('completed', 7, 'queued'))
        self.assertEqual(Path(result['log']).read_text(), 'JOB_OUTPUT_39\n')
        self.assertIn('exit code: 7', self.queued()[0][4])

    def test_arguments_are_literal_and_stdin_is_closed(self):
        completed, _, result = self.run_job(
            'import sys; print(repr(sys.argv[1])); print(repr(sys.stdin.read()))',
            '$(touch unwanted); `false`')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(Path(result['log']).read_text(), "'$(touch unwanted); `false`'\n''\n")
        self.assertFalse((self.root / 'unwanted').exists())

    def test_preflight_refuses_to_run_without_supported_queue_or_thread(self):
        for setting, value in [('CODEX_THREAD_ID', ''), ('PROBE_EXIT', '2')]:
            with self.subTest(setting=setting):
                original = self.env.copy()
                self.env[setting] = value
                completed, receipts, result = self.run_job('from pathlib import Path; Path("ran").touch()')
                self.assertEqual(completed.returncode, 2)
                self.assertIn('CODEX_THREAD_ID' if setting == 'CODEX_THREAD_ID' else 'queue is unavailable',
                              completed.stderr)
                self.assertIn('run-job/scripts/run_job.py', completed.stderr)
                self.assertEqual(receipts, [])
                self.assertIsNone(result)
                self.assertFalse((self.root / 'ran').exists())
                self.assertEqual(self.queued(), [])
                self.env = original

    @unittest.skipIf(os.geteuid() == 0, 'root can write to a read-only directory')
    def test_preflight_refuses_when_codex_home_is_not_writable(self):
        home = Path(self.env['CODEX_HOME'])
        home.chmod(0o500)
        self.addCleanup(home.chmod, 0o700)
        completed, receipts, result = self.run_job('from pathlib import Path; Path("ran").touch()')
        self.assertEqual(completed.returncode, 2)
        self.assertIn('cannot write to {}'.format(home), completed.stderr)
        self.assertIn('escalated permissions', completed.stderr)
        self.assertIn('run-job/scripts/run_job.py', completed.stderr)
        self.assertEqual((receipts, result), ([], None))
        self.assertFalse((self.root / 'ran').exists())
        self.assertEqual(self.queued(), [])

    def test_queue_failure_retains_job_result_without_repeating_the_job(self):
        self.env['QUEUE_EXIT'] = '9'
        completed, _, result = self.run_job('print("finished once")')
        self.assertEqual(completed.returncode, 75)
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['notification'], 'failed')
        self.assertEqual(result['queue_exit_code'], 9)
        self.assertEqual(Path(result['log']).read_text(), 'finished once\n')
        self.assertEqual(len(self.queued()), 1)

    def test_result_write_failure_still_delivers_completed_job_status(self):
        release = self.root / 'release'
        process = subprocess.Popen(self.argv(
            WAIT_FOR_RELEASE.format('release') + 'print("finished once")\nsys.exit(7)\n'),
            cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            receipt = json.loads(process.stdout.readline())
            result_path = Path(receipt['result'])
            result_path.with_suffix('.tmp').mkdir()
            release.write_text('finish')
            output, error = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 74, error)
            final = json.loads(output.splitlines()[-1])
            self.assertEqual(final['status'], 'completed')
            self.assertEqual(final['exit_code'], 7)
            self.assertEqual(final['notification'], 'queued')
            self.assertIn('result_write_error', final)
            self.assertIn('result_write_error', error)
            self.assertEqual(json.loads(result_path.read_text())['status'], 'running')
            self.assertEqual(Path(final['log']).read_text(), 'finished once\n')
            queued = self.queued()
            self.assertEqual(len(queued), 1)
            self.assertIn('Status: completed; exit code: 7', queued[0][4])
            self.assertIn('result.json may be stale', queued[0][4])
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_invalid_utf8_queue_output_preserves_acceptance(self):
        self.env['INVALID_QUEUE_OUTPUT'] = '1'
        completed, _, result = self.run_job('print("finished once")')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(result['notification'], 'queued')
        self.assertEqual(result['queue_output'], 'accepted \ufffd\n')
        self.assertEqual(result['queue_error'], 'diagnostic \ufffd\n')
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(Path(result['log']).read_text(), 'finished once\n')
        self.assertEqual(len(self.queued()), 1)

    def test_closed_receipt_pipe_does_not_stop_job_or_delivery(self):
        process = subprocess.Popen(self.argv('import sys; print("finished once"); sys.exit(7)'),
                                   cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        process.stdout.close()
        _, error = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 7, error)
        result_path, = self.root.glob('astack-codex-job-*/result.json')
        result = json.loads(result_path.read_text())
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['exit_code'], 7)
        self.assertEqual(result['notification'], 'queued')
        self.assertEqual(Path(result['log']).read_text(), 'finished once\n')
        self.assertEqual(len(self.queued()), 1)

    def test_killing_the_launching_process_group_still_queues_completion(self):
        for code in (0, 3):
            with self.subTest(code=code):
                (self.root / 'queued.jsonl').unlink(missing_ok=True)
                release = self.root / f'release-{code}'
                pidfile = self.root / f'leftover-{code}.pid'
                job = WAIT_FOR_RELEASE.format(str(release)) + 'import subprocess\n' + WRITE_PID + f'''
leftover = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
write_pid(sys.argv[1], leftover.pid)
print("finished after host loss")
sys.exit({code})
'''
                launcher = subprocess.Popen(self.argv(job, str(pidfile)), cwd=self.root, env=self.env,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                            start_new_session=True)
                try:
                    receipt = json.loads(launcher.stdout.readline())
                    self.assertEqual(receipt['status'], 'running')
                    os.killpg(launcher.pid, signal.SIGKILL)
                    launcher.wait(timeout=5)
                    launcher.stdout.close()
                    launcher.stderr.close()
                    release.write_text('go')
                    self.assert_stops(self.pid_from(pidfile))
                    result_path = Path(receipt['result'])
                    deadline = time.monotonic() + 10
                    while 'notification_finished_at' not in json.loads(result_path.read_text()):
                        self.assertLess(time.monotonic(), deadline, 'completion was never queued')
                        time.sleep(0.01)
                    result = json.loads(result_path.read_text())
                    self.assertEqual((result['status'], result['exit_code']), ('completed', code))
                    self.assertEqual((result['cleanup'], result['notification']), ('ok', 'queued'))
                    self.assertEqual(Path(result['log']).read_text(), 'finished after host loss\n')
                    queued = self.queued()
                    self.assertEqual(len(queued), 1)
                    self.assertIn(f'Status: completed; exit code: {code}', queued[0][4])
                finally:
                    release.touch()
                    if launcher.poll() is None:
                        launcher.kill()
                    launcher.communicate()

    def test_queue_timeout_records_uncertainty_without_repeating_job(self):
        self.env['HANG_QUEUE'] = '1'
        completed = subprocess.run(
            [sys.executable, '-S', '-c', SHORT_QUEUE_TIMEOUT,
             *self.argv('open("runs", "a").write("run\\n"); print("finished once")')[2:]],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=40)
        result = json.loads(completed.stdout.splitlines()[-1])
        self.assertEqual(completed.returncode, 75, completed.stderr)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['notification'], 'unknown')
        self.assertIn('timed out', result['queue_error'])
        self.assertEqual(Path(result['log']).read_text(), 'finished once\n')
        self.assertEqual((self.root / 'runs').read_text(), 'run\n')
        self.assertEqual(len(self.queued()), 1)

    def test_timeout_stops_job_and_queues_failure(self):
        completed, _, result = self.run_job('import time; time.sleep(120)', limit=('--timeout', '0.2'))
        self.assertEqual(completed.returncode, 124, completed.stderr)
        self.assertEqual(result['status'], 'timed_out')
        self.assertEqual(result['notification'], 'queued')
        self.assertIn('exit code: 124', self.queued()[0][4])
        with self.assertRaises(ProcessLookupError):
            os.kill(result['command_pid'], 0)

    def test_interrupt_stops_job_without_waking_cancelled_work(self):
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                pidfile = self.root / f'{signum.name}.pid'
                process = subprocess.Popen(self.argv(GRANDCHILD, str(pidfile)), cwd=self.root,
                                           env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True)
                try:
                    receipt = json.loads(process.stdout.readline())
                    grandchild = self.pid_from(pidfile)
                    process.send_signal(signum)
                    _, error = process.communicate(timeout=10)
                    result = json.loads(Path(receipt['result']).read_text())
                    self.assertEqual(process.returncode, 128 + signum, error)
                    self.assertEqual(result['status'], 'cancelled')
                    self.assertEqual(result['exit_code'], 128 + signum)
                    self.assertEqual(result['notification'], 'skipped')
                    self.assertEqual(result['cleanup'], 'ok')
                    self.assertEqual(self.queued(), [])
                    with self.assertRaises(ProcessLookupError):
                        os.kill(result['command_pid'], 0)
                    self.assert_stops(grandchild)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()

    def test_interrupt_during_delivery_preserves_result_and_records_uncertainty(self):
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                (self.root / 'queued.jsonl').unlink(missing_ok=True)
                self.env['CANCEL_QUEUE'] = signum.name
                completed, _, result = self.run_job('print("finished before cancellation")')
                self.assertEqual(completed.returncode, 128 + signum, completed.stderr)
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['exit_code'], 0)
                self.assertEqual(result['notification'], 'unknown')
                self.assertEqual(Path(result['log']).read_text(), 'finished before cancellation\n')
                self.assertEqual(len(self.queued()), 1)

    def test_deadline_and_a_job_exiting_124_are_reported_differently(self):
        for limit, code, status in [('5', 'import sys; sys.exit(124)', 'completed'),
                                    ('0.2', 'import time; time.sleep(120)', 'timed_out')]:
            with self.subTest(status=status):
                (self.root / 'queued.jsonl').unlink(missing_ok=True)
                completed, _, result = self.run_job(code, limit=('--timeout', limit))
                self.assertEqual(completed.returncode, 124, completed.stderr)
                self.assertEqual((result['status'], result['exit_code']), (status, 124))
                self.assertIn(f'Status: {status}; exit code: 124', self.queued()[0][4])

    def test_long_lived_process_without_deadline_queues_its_exit(self):
        completed, receipts, result = self.run_job(
            'import time; time.sleep(0.1); print("server stopped"); raise SystemExit(3)',
            limit=('--no-timeout',))
        self.assertEqual(completed.returncode, 3, completed.stderr)
        self.assertEqual(receipts[0]['status'], 'running')
        self.assertEqual((result['status'], result['exit_code']), ('completed', 3))
        self.assertEqual(result['notification'], 'queued')
        self.assertEqual(Path(result['log']).read_text(), 'server stopped\n')
        self.assertIn('Status: completed; exit code: 3', self.queued()[0][4])

    def test_leftover_group_processes_stop_after_the_job_exits(self):
        pidfile = self.root / 'leftover.pid'
        completed, _, result = self.run_job(LEFTOVER, str(pidfile))
        leftover = self.pid_from(pidfile)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((result['status'], result['exit_code']), ('completed', 0))
        self.assertEqual(result['cleanup'], 'ok')
        self.assertEqual(result['notification'], 'queued')
        self.assert_stops(leftover)

    def test_unverified_cleanup_is_reported_in_result_notification_and_exit_code(self):
        completed, _, result = self.run_job('print("clean")')
        self.assertEqual((completed.returncode, result['cleanup']), (0, 'ok'))
        self.assertNotIn('Cleanup failed', self.queued()[0][4])
        pidfile = self.root / 'holder.pid'
        completed = subprocess.run(
            [sys.executable, '-c', UNVERIFIABLE_CLEANUP, str(SKILLS / 'run-job/scripts'),
             *self.argv(ZOMBIE_MEMBER, str(pidfile))[2:]],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.pid_from(pidfile)
        result = json.loads(completed.stdout.splitlines()[-1])
        self.assertEqual(completed.returncode, 125, completed.stderr)
        self.assertEqual((result['status'], result['exit_code']), ('completed', 0))
        self.assertEqual(result['cleanup'], 'failed')
        self.assertEqual(result['notification'], 'queued')
        self.assertEqual(len(self.queued()), 2)
        self.assertIn('Status: completed; exit code: 0. Cleanup failed', self.queued()[1][4])

    def test_large_probe_and_queue_output_is_captured_without_stalling(self):
        self.env['LARGE_OUTPUT'] = '1'
        completed, _, result = self.run_job('print("finished once")')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(result['notification'], 'queued')
        self.assertEqual(result['queue_output'], 'o' * LARGE)
        self.assertEqual(result['queue_error'], 'e' * LARGE)
        self.assertEqual(len(self.queued()), 1)

    def test_launch_failure_is_reported_to_thread(self):
        command = self.argv('unused')
        command[command.index('--') + 1:] = [str(self.root / 'missing-executable')]
        completed = subprocess.run(command, cwd=self.root, env=self.env, capture_output=True,
                                   text=True, timeout=10)
        result = json.loads(completed.stdout.splitlines()[-1])
        self.assertEqual(completed.returncode, 127, completed.stderr)
        self.assertEqual(result['status'], 'failed_to_start')
        self.assertEqual(result['notification'], 'queued')
        self.assertIn('exit code: 127', self.queued()[0][4])


    def test_missing_run_job_skill_is_reported_before_anything_starts(self):
        skill = self.root / 'skills' / 'codex-background-jobs'
        shutil.copytree(SCRIPT.parents[1], skill, ignore=shutil.ignore_patterns('__pycache__'))
        completed = subprocess.run(
            [sys.executable, str(skill / 'scripts' / 'run.py'), '--label', 'fixture', '--timeout', '5',
             '--', 'touch', str(self.root / 'ran')],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn('the run-job skill is missing', completed.stderr)
        self.assertNotIn('Traceback', completed.stderr)
        self.assertFalse((self.root / 'ran').exists())
        self.assertEqual(self.queued(), [])

if __name__ == '__main__':
    unittest.main()
