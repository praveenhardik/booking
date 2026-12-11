/**
 * Cross-terminal launcher for INPAND Bus.
 * Allows `npm install`, `npm start`, `npm run dev`, and `npm test`
 * to work from Command Prompt (cmd), Git Bash, or any terminal.
 */
const fs = require('fs');
const http = require('http');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

const ROOT_DIR = __dirname;

function loadDotEnv() {
  const envPath = path.join(ROOT_DIR, '.env');
  if (!fs.existsSync(envPath)) return;
  const lines = fs.readFileSync(envPath, 'utf8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const eqIndex = line.indexOf('=');
    if (eqIndex <= 0) continue;
    const key = line.slice(0, eqIndex).trim();
    let val = line.slice(eqIndex + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    if (!(key in process.env)) {
      process.env[key] = val;
    }
  }
}

function findPython() {
  const candidates = process.platform === 'win32'
    ? [
        { cmd: 'python', prefixArgs: [] },
        { cmd: 'py', prefixArgs: ['-3'] },
        { cmd: 'python3', prefixArgs: [] }
      ]
    : [
        { cmd: 'python3', prefixArgs: [] },
        { cmd: 'python', prefixArgs: [] }
      ];

  for (const candidate of candidates) {
    const res = spawnSync(candidate.cmd, [...candidate.prefixArgs, '--version'], {
      cwd: ROOT_DIR,
      encoding: 'utf8',
      stdio: 'pipe'
    });
    const out = `${res.stdout || ''} ${res.stderr || ''}`;
    if (res.status === 0 && /Python 3\./i.test(out)) {
      return candidate;
    }
  }
  return null;
}

function getTargetPort(extraArgs) {
  const idx = extraArgs.indexOf('--port');
  if (idx !== -1 && extraArgs[idx + 1]) {
    const parsed = parseInt(extraArgs[idx + 1], 10);
    if (!Number.isNaN(parsed)) return parsed;
  }
  const envPort = parseInt(process.env.TRAVEL_HUB_PORT || '8080', 10);
  return Number.isNaN(envPort) ? 8080 : envPort;
}

function checkExistingServer(port) {
  return new Promise((resolve) => {
    const req = http.get(
      { host: '127.0.0.1', port, path: '/api/health', timeout: 800 },
      (res) => {
        let body = '';
        res.on('data', (chunk) => { body += chunk; });
        res.on('end', () => {
          try {
            resolve(JSON.parse(body));
          } catch {
            resolve(null);
          }
        });
      }
    );
    req.on('error', () => resolve(null));
    req.on('timeout', () => {
      req.destroy();
      resolve(null);
    });
  });
}

function findListeningPythonPidOnWindows(port) {
  if (process.platform !== 'win32') return null;
  const net = spawnSync('netstat', ['-ano', '-p', 'tcp'], { encoding: 'utf8', stdio: 'pipe' });
  if (net.status !== 0 || !net.stdout) return null;
  const portPattern = new RegExp(`:${port}\\s+.*LISTENING\\s+(\\d+)`, 'i');
  for (const line of net.stdout.split(/\r?\n/)) {
    const match = line.match(portPattern);
    if (match) {
      const pid = parseInt(match[1], 10);
      if (!Number.isNaN(pid)) {
        const task = spawnSync('tasklist', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], {
          encoding: 'utf8',
          stdio: 'pipe'
        });
        if (task.status === 0 && /python|py\.exe/i.test(task.stdout || '')) {
          return pid;
        }
      }
    }
  }
  return null;
}

async function stopStaleServerIfOwned(port) {
  const health = await checkExistingServer(port);
  if (!health || health.status !== 'ok') return;

  let targetPid = (health.app === 'inpand-bus' && typeof health.pid === 'number') ? health.pid : null;
  if (!targetPid) {
    targetPid = findListeningPythonPidOnWindows(port);
  }

  if (targetPid && targetPid !== process.pid) {
    try {
      process.kill(targetPid);
      await new Promise((r) => setTimeout(r, 500));
      return;
    } catch (_) {}
  }

  console.warn(`Notice: another server is already running on port ${port}.`);
  console.warn('If it is an older version of this app, stop that terminal (Ctrl+C) and run npm start again.');
}

function buildChildEnv() {
  const childEnv = { ...process.env, PYTHONUNBUFFERED: '1' };
  if (childEnv.BROWSER && /vscode|code/i.test(childEnv.BROWSER)) {
    delete childEnv.BROWSER;
  }
  return childEnv;
}

function runPythonOnce(python, args) {
  const child = spawn(python.cmd, [...python.prefixArgs, ...args], {
    cwd: ROOT_DIR,
    stdio: 'inherit',
    env: buildChildEnv()
  });

  const forwardSignal = (sig) => {
    if (!child.killed) {
      child.kill(sig);
    }
  };
  process.on('SIGINT', () => forwardSignal('SIGINT'));
  process.on('SIGTERM', () => forwardSignal('SIGTERM'));

  child.on('exit', (code, signal) => {
    if (signal) {
      process.exit(1);
    }
    process.exit(code ?? 0);
  });
}

async function runServerWithReload(python, extraArgs) {
  const port = getTargetPort(extraArgs);
  await stopStaleServerIfOwned(port);

  let currentChild = null;
  let restarting = false;
  let shuttingDown = false;
  let firstLaunch = true;

  const spawnServer = () => {
    const args = ['server.py', ...extraArgs];
    if (!firstLaunch && !args.includes('--no-browser')) {
      args.push('--no-browser');
    }
    firstLaunch = false;
    currentChild = spawn(python.cmd, [...python.prefixArgs, ...args], {
      cwd: ROOT_DIR,
      stdio: 'inherit',
      env: buildChildEnv()
    });
    currentChild.on('exit', (code) => {
      if (restarting) {
        restarting = false;
        spawnServer();
        return;
      }
      if (!shuttingDown) {
        process.exit(code ?? 0);
      }
    });
  };

  let debounceTimer = null;
  const triggerRestart = (filename) => {
    if (!filename || !filename.endsWith('.py')) return;
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      if (!currentChild || currentChild.killed) return;
      console.log(`\n[reload] Detected change in ${filename}, restarting server...`);
      restarting = true;
      currentChild.kill();
    }, 250);
  };

  for (const dir of [ROOT_DIR, path.join(ROOT_DIR, 'providers'), path.join(ROOT_DIR, 'data')]) {
    if (fs.existsSync(dir)) {
      try {
        fs.watch(dir, (_, filename) => triggerRestart(filename));
      } catch (_) {}
    }
  }

  const shutdown = () => {
    shuttingDown = true;
    if (currentChild && !currentChild.killed) {
      currentChild.kill('SIGINT');
    }
    process.exit(0);
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  spawnServer();
}

async function main() {
  loadDotEnv();
  const [, , mode = 'start', ...extraArgs] = process.argv;
  const python = findPython();

  if (!python) {
    console.error('Error: Python 3 was not found in PATH.');
    console.error('Install Python 3 from https://www.python.org/downloads/ and make sure "Add Python to PATH" is checked.');
    process.exit(1);
  }

  if (mode === 'test') {
    runPythonOnce(python, ['-m', 'unittest', 'discover', '-s', 'tests', '-v', ...extraArgs]);
    return;
  }

  if (mode === 'check') {
    runPythonOnce(python, ['-c', 'import server, database, config; print("OK:", server.__name__)']);
    return;
  }

  await runServerWithReload(python, extraArgs);
}

main();
