#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""test_vm.py ISO [--real] - packages in Banana OS, in QEMU, before they are published.

The live system of ISO reads the repository in OUT/repo (packages.py stage), served
by this script. Each package of OUT/NEW.json is installed with `apt install` - with
what it needs -, its files are checked, its tests are run (packages/NAME.toml), and it
is removed again. No command of another app may be taken over.

--real: the repository as everybody gets it, from the source the system comes with:
what is in published/ (without --all: the newest one) is installed from there."""
import argparse, http.server, json, os, re, socket, subprocess, sys, tempfile, threading, time, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get('OUT', ROOT / 'out')).resolve()
PORT = 8123
ap = argparse.ArgumentParser()
ap.add_argument('iso')
ap.add_argument('--real', action='store_true')
ap.add_argument('--all', action='store_true')
ap.add_argument('--only', default='', help='these of them: NAME,...')
ap.add_argument('--mem', default='8192')
a = ap.parse_args()
KVM = os.access('/dev/kvm', os.R_OK | os.W_OK)
T = 1 if KVM else 6
RES = []
TMP = Path(tempfile.mkdtemp(prefix='bp-'))        # (sockets: a short path)
LOG = OUT / 'logs' / Path(a.iso).stem
LOG.mkdir(parents=True, exist_ok=True)


class Machine:
    def __init__(self):
        self.buf, self.count = b'', 0
        self.q = subprocess.Popen(['qemu-system-x86_64', '-m', a.mem, '-smp', '4' if KVM else '2', '-display', 'none', '-vga', 'std', '-no-reboot', '-cdrom', a.iso, '-boot', 'd',
                                   '-nic', 'user,model=virtio-net-pci', '-monitor', f'unix:{TMP / "mon"},server=on,wait=off',
                                   '-chardev', f'socket,id=ser,path={TMP / "ser"},server=on,wait=off', '-serial', 'chardev:ser']
                                  + (['-enable-kvm', '-cpu', 'host'] if KVM else ['-cpu', 'max,avx2=off']), stdout=subprocess.DEVNULL, stderr=(LOG / 'qemu.log').open('wb'))
        self.s = socket.socket(socket.AF_UNIX)
        for _ in range(200):
            try: self.s.connect(str(TMP / 'ser')); break
            except OSError: time.sleep(0.05)
        self.s.settimeout(0.1)

    def shot(self, name):
        with socket.socket(socket.AF_UNIX) as c:
            c.connect(str(TMP / 'mon'))
            c.sendall(f'screendump {LOG / name}.ppm\n'.encode())
            time.sleep(1)

    def text(self, at): return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', self.buf[at:].decode(errors='replace')).replace('\r', '')

    def wait(self, rx, secs, at):
        end = time.monotonic() + secs * T
        while time.monotonic() < end:
            try: self.buf += self.s.recv(65536)
            except socket.timeout: pass
            m = re.search(rx, self.text(at))
            if m or self.q.poll() is not None: return m
        return None

    def cmd(self, line, secs=60):
        """what it printed, and its exit code (None: it did not end)"""
        self.count += 1
        at = len(self.buf)
        self.s.sendall(f'{line}; echo rc-$? E{self.count}_$((40+2))\r'.encode())
        self.wait(r'E%d_42' % self.count, secs, at)
        t = self.text(at)
        t = t[t.rfind('$((40+2))') + 9:]
        m = re.search(r'rc-(\d+) E%d_42' % self.count, t)
        return (t[:m.start()] if m else t).strip('\n'), int(m[1]) if m else None


def check(what, ok, out=''):
    RES.append(bool(ok))
    print(('PASS ' if ok else 'FAIL ') + what, flush=True)
    if not ok and out: print('       ' + str(out).strip()[-2500:].replace('\n', '\n       '), flush=True)
    return ok


class Web(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *x, **k): super().__init__(*x, directory=str(OUT / 'repo'), **k)
    def log_message(self, *_): pass


def try_out(name, tests):
    """one package: in, tried, out again"""
    theirs = m.cmd('ls -l /bin | grep -v "/apps/%s/" | sort' % name)[0]
    t0 = time.monotonic()
    out, rc = m.cmd(f'doas apt install {name}', 900)
    if not a.real and '10.0.2.2' not in m.cmd(f'cat /apps/{name}/.origin')[0]:      # (the image has that version too: this one, not that)
        out, rc = m.cmd(f'doas apt reinstall {name}', 900)
        rc = rc if '10.0.2.2' in m.cmd(f'cat /apps/{name}/.origin')[0] else -1
    if not check(f'{name}: installs ({time.monotonic() - t0:.0f} s)', rc == 0 and re.search(rf'^\W*{re.escape(name)}\b', m.cmd('pkg list')[0], re.M), out): return
    out, rc = m.cmd(f'pkg verify {name}', 300)
    check(f'{name}: its files are right', rc == 0 and '0 damaged' in out, out)
    after = m.cmd('ls -l /bin | grep -v "/apps/%s/" | sort' % name)[0]
    gone = [l for l in theirs.splitlines() if l.startswith('l') and l.split(' -> ')[-1] not in after]
    check(f"{name}: takes no other app's command", not gone, gone)
    for i, t in enumerate(tests):
        t0 = time.monotonic()
        if 'window' in t:
            # (started again while the desktop is not ready for windows)
            m.cmd('pgrep -x desktop > /dev/null || startx; for i in $(seq 60); do pgrep -x desktop > /dev/null && break; sleep 1; done; sleep 5', 90)
            have = f'grep -q "^win .*{t["window"]}" /proc/sysload'
            _, rc = m.cmd(f'for i in $(seq {20 * T}); do {have} && break; pgrep -x {name} > /dev/null || (pkg run {name} >> /tmp/{name}.log 2>&1 &); sleep 3; done; sleep 3; {have}', 90)
            m.shot(f'{name}-{i}')
            check(f'{name}: opens its window', rc == 0, m.cmd(f'cat /tmp/{name}.log; grep "^win\\|^app" /proc/sysload; dmesg | tail -20')[0])
            m.cmd(f'pkill -x {name}; sleep 1')
            continue
        out, rc = m.cmd(t['run'], t.get('secs', 120))
        ok = re.search(t['prints'], out, re.M) if 'prints' in t else rc == 0
        check(f'{name}: {t["run"][:90]} ({time.monotonic() - t0:.0f} s)', ok and rc is not None, f'{out}\n(code {rc})')
    out, rc = m.cmd(f'doas apt remove {name}; doas apt autoremove; ls -d /apps/{name}', 120)
    check(f'{name}: is removed', re.search(r'No such file', out), out)


m = None
try:
    new = json.loads((OUT / 'NEW.json').read_text())['packages'] if (OUT / 'NEW.json').exists() else []
    m = Machine()
    check('Banana OS starts', m.wait(r'banana@[\w-]+:[^\n]*\$ ', 180, 0), m.text(0))
    m.cmd('cd; for i in $(seq 100); do ifconfig | grep -q "inet 10.0.2.15" && break; sleep 0.1; done')
    print('     ' + m.cmd('cat /proc/version')[0], flush=True)
    if a.real:
        src = m.cmd('apt sources')[0]
        check('the official repository is a source of the system', re.search(r'https://[a-z0-9-]+\.github\.io/Banana-Packages  \(signed\)', src), src)
        want = {}
        for f in (ROOT / 'published').glob('*.txt'):
            r = dict(l.split(': ', 1) for l in f.read_text().splitlines() if ': ' in l)
            want[f.stem] = r
        rows = sorted(want.values(), key=lambda r: r['Published'])
        names = list(dict.fromkeys(r['Package'] for r in rows))
        end = time.monotonic() + 900                      # (what the servers keep is up to 10 minutes old)
        while True:
            out, rc = m.cmd('apt update', 120)
            shown = m.cmd('apt list')[0]
            ok = rc == 0 and 'failed' not in out and all(re.search(rf'^{re.escape(n)} ', shown, re.M) for n in names)
            if ok or time.monotonic() > end: break
            time.sleep(30)
        check('its list is read, and its signature is good', ok, out + '\n' + shown[-1500:])
        small = sorted(names, key=lambda n: min(int(r['Size']) for r in rows if r['Package'] == n))
        for n in (names if a.all else small[:1]):
            try_out(n, tomllib.loads((ROOT / 'packages' / f'{n}.toml').read_text())['test'])
    else:
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), Web)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        key = (OUT / 'repo.key').read_text().strip()
        # (not the published ones. This one before the image's, which may have the same
        # version, and has what a package needs: gcc for rust)
        for url in re.findall(r'https://[a-z0-9-]+\.github\.io/Banana-Packages', m.cmd('apt sources')[0]): m.cmd(f'doas apt remove-repo {url}')
        m.cmd(f'doas apt add-repo http://10.0.2.2:{PORT} key={key}')
        m.cmd("""doas sh -c 'cd /etc/pkg && grep -v "^repo builtin:" sources.list > /tmp/s && echo "repo builtin: trusted" >> /tmp/s && cat /tmp/s > sources.list; rm /tmp/s'""")
        out, rc = m.cmd('apt sources; apt update', 120)
        check('its list is read', rc == 0 and 'failed' not in out, out)
        for n in new:
            if not a.only or n['name'] in a.only.split(','): try_out(n['name'], n['test'])
    out = m.cmd('dmesg | grep -i "page fault\\|panic\\|crashed"')[0]
    check('no program stopped, nor the kernel', not out.strip(), out)
finally:
    if m:
        m.q.kill()
        (LOG / 'serial.log').write_bytes(m.buf)
    for f in TMP.iterdir(): f.unlink()
    TMP.rmdir()
print(f'{sum(RES)}/{len(RES)} passed')
sys.exit(0 if RES and all(RES) else 1)
