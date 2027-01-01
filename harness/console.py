"""Event sources for the terminal: local filesystem and one cancellable turn."""
import os
import sys
from pathlib import Path


class Watch:
    """Watch directories (stores use atomic replace); stat fallback off Linux."""

    def __init__(self, root, db_path):
        self.fd = -1
        if not sys.platform.startswith('linux'):
            return
        import ctypes
        libc = ctypes.CDLL(None)
        if not hasattr(libc, 'inotify_init1'):
            return
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        self.add = libc.inotify_add_watch
        self.dirs = {root, root / 'sessions', root / '.unimatrix',
                     db_path.parent if db_path else root / 'index'}
        self.refresh()

    def refresh(self):
        if self.fd < 0:
            return
        # MODIFY, ATTRIB, CLOSE_WRITE, MOVE, CREATE, DELETE, DELETE_SELF, MOVE_SELF.
        for directory in self.dirs:
            if directory.is_dir() and self.add(self.fd, os.fsencode(directory), 0x0fce) < 0:
                self.close()
                return
        self.complete = all(d.is_dir() or d.parent in self.dirs and d.parent.is_dir()
                            for d in self.dirs)

    def drain(self):
        os.read(self.fd, 65536)
        self.refresh()  # newly created sessions/index directories

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class Turn:
    """Keep terminal ownership in the parent, run the same one-shot CLI in a child."""

    def __init__(self, root, args, prompt, again=None):
        import subprocess
        import tempfile
        # Isolated (-I) as this process is (bin/unimatrix runs python3 -I).
        cmd = [sys.executable, *(['-I'] if sys.flags.isolated else []), str(Path(__file__).resolve().parents[1] / 'bin/unimatrix'),
               'chat', '--root', str(root), '--session', args.session,
               '--budget', str(args.budget), '--binding', args.binding]
        if args.max_steps:
            cmd += ['--max-steps', str(args.max_steps)]
        if again:
            cmd.append(f'--{again}')
        if args.no_recall:
            cmd.append('--no-recall')
        for name in ('objective', 'designation', 'vault', 'db'):
            value = getattr(args, name, None)
            if value is not None:
                cmd.append(f'--{name}={value}')
        # Never put the draft on the command line or block on a full pipe.
        with tempfile.TemporaryFile() as source:
            source.write(prompt.encode('utf-8'))
            source.seek(0)
            self.proc = subprocess.Popen(cmd, stdin=source, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.PIPE, start_new_session=True,
                                         env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.fd = self.proc.stderr.fileno()

    def finish(self, cancel=False):
        if cancel:
            self.proc.kill()
        self.proc.stderr.close()
        result = self.proc.wait()
        if cancel:
            return 'Turn stopped · /retry goes on with the steps left, /restart sends it again'
        if result == 2:
            return 'Configuration error · ^O providers: select model or relink key'
        if result:
            return 'Turn failed · see history · /retry or /resume goes on, /restart sends it again · ^O provider'
        return ''
