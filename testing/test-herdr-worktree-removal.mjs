import assert from "node:assert/strict";
import { execFile as execFileCallback } from "node:child_process";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import vm from "node:vm";
import test from "node:test";

const execFile = promisify(execFileCallback);
const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_NOSYSTEM: "1" };
const source = readFileSync(new URL("../patches/herdr-worktrees/mods/wt-worktree/main.js", import.meta.url), "utf8")
  .replace(/^import .+;\n/gm, "")
  .replace(/export default class (\w+) extends View/, "globalThis.Worktree = class $1 extends View");

async function git(cwd, ...args) {
  const { stdout } = await execFile("git", args, { cwd, env: gitEnv });
  return stdout.trim();
}

async function repository(t, { detached = false, unmerged = false } = {}) {
  const directory = mkdtempSync(join(tmpdir(), "herdr remove "));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const main = join(directory, "main checkout");
  const linked = join(directory, "topic checkout");
  mkdirSync(main);
  await git(main, "init", "--initial-branch=main");
  await git(main, "config", "user.name", "Test");
  await git(main, "config", "user.email", "test@example.invalid");
  await git(main, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "initial");
  await git(main, "worktree", "add", ...(detached ? ["--detach"] : ["-b", "feature/topic"]), linked);
  if (unmerged) {
    writeFileSync(join(linked, "unique.txt"), "keep this commit\n");
    await git(linked, "add", "unique.txt");
    await git(linked, "-c", "commit.gpgsign=false", "commit", "-m", "unique topic commit");
  }
  return { directory, main, linked };
}

function element(kind) {
  const node = { kind, children: [], attributes: {} };
  const proxy = new Proxy(node, {
    get(target, key) {
      if (key in target) return target[key];
      if (key === "when") return (condition, callback) => condition ? callback(proxy) : proxy;
      if (key === "child") return child => { target.children.push(child); return proxy; };
      if (key === "on_change") return callback => { target.change = callback; return proxy; };
      return value => { target.attributes[key] = value; return proxy; };
    },
  });
  return proxy;
}

function checkboxIn(node) {
  if (!node || typeof node !== "object") return null;
  if (node.kind === "checkbox") return node;
  return node.children.map(checkboxIn).find(Boolean) ?? null;
}

function fixture(repo, overrides = {}) {
  const calls = [], actions = [], closed = [], tasks = [];
  let props = { action: "remove", space: "test-space", overlay: "remove-dialog" };
  const space = { id: "test-space", name: "topic", folder: repo.linked, machine: null, tabs: [] };
  const context = vm.createContext({
    View: class {},
    div: () => element("div"), v_flex: () => element("column"), h_flex: () => element("row"),
    Checkbox: { new: () => element("checkbox") },
    InputState: { new: ({ value }) => ({ on() {}, focus() {}, value: () => value }) },
    theme: () => ({}),
    home: () => repo.directory,
    props: () => props,
    spaces: () => [space],
    panes: () => [],
    run: (command, args) => actions.push({ command, args }),
    closeOverlay: id => closed.push(id),
    exec: async (command, args, options) => {
      assert.equal(command, "git", "Tests must not run desktop/core commands");
      assert.ok(options.cwd.startsWith(repo.directory), "Git must stay in the disposable repository");
      calls.push({ args: Array.from(args), options });
      try {
        const { stdout, stderr } = await execFile(command, Array.from(args), { cwd: options.cwd, env: gitEnv });
        return { code: 0, stdout, stderr };
      } catch (error) {
        return { code: error.code, stdout: error.stdout ?? "", stderr: error.stderr ?? "" };
      }
    },
    ...overrides,
  });
  vm.runInContext(source, context);
  const cx = {
    notify() {}, focus_handle: () => ({ focus() {} }), timer: { after() {} },
    spawn(callback) { const task = callback(cx); tasks.push(task); return task; },
  };
  const dialog = new context.Worktree();
  const initialize = async () => { dialog.init({}, cx); await Promise.all(tasks); };
  return { context, dialog, cx, calls, actions, closed, initialize, setProps: value => { props = value; } };
}

const branchDeletes = fixture => fixture.calls.filter(call => call.args[0] === "branch" && call.args[1] === "-d");

test("checkbox defaults on for every removal dialog and can be explicitly unchecked", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  await host.initialize();
  assert.equal(host.dialog.branch, "feature/topic");
  assert.equal(host.dialog.deleteBranch, true);
  const checkbox = checkboxIn(host.dialog.render(host.cx));
  assert.ok(checkbox);
  assert.equal(checkbox.attributes.checked, true);
  checkbox.change(false, host.cx);
  assert.equal(host.dialog.deleteBranch, false);
  assert.equal(checkboxIn(host.dialog.render(host.cx)).attributes.checked, false);
  await host.initialize();
  assert.equal(host.dialog.deleteBranch, true, "A new dialog must not inherit the previous opt-out");
  host.dialog.busy = true;
  const busyCheckbox = checkboxIn(host.dialog.render(host.cx));
  assert.equal(busyCheckbox.attributes.disabled, true);
  busyCheckbox.change(false, host.cx);
  assert.equal(host.dialog.deleteBranch, true, "The choice must not change during removal");
});

test("removes a clean merged checkout, then safely deletes its local branch", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  await host.initialize();
  await host.dialog.work(host.cx);
  assert.equal(host.dialog.error, "");
  assert.equal(existsSync(repo.linked), false);
  await assert.rejects(git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
  const deletion = branchDeletes(host)[0];
  assert.deepEqual(deletion.args, ["branch", "-d", "--", "feature/topic"]);
  assert.equal(deletion.options.cwd, repo.main);
  assert.ok(host.calls.findIndex(call => call.args[0] === "worktree" && call.args[1] === "remove") < host.calls.indexOf(deletion));
  assert.deepEqual(host.closed, ["remove-dialog"]);
  assert.equal(await git(repo.main, "branch", "--show-current"), "main");
  assert.ok(!host.calls.some(call => call.args.includes("-D") || call.args.includes("push")));
});

test("unchecked checkbox removes the checkout but preserves the local branch", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  await host.initialize();
  checkboxIn(host.dialog.render(host.cx)).change(false, host.cx);
  assert.equal(await host.dialog.remove(), "");
  assert.equal(existsSync(repo.linked), false);
  assert.ok(await git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
  assert.equal(branchDeletes(host).length, 0);
});

test("unmerged branch is retained with a partial-success warning and no destructive retry", async t => {
  const repo = await repository(t, { unmerged: true });
  const commit = await git(repo.linked, "rev-parse", "HEAD");
  const host = fixture(repo);
  await host.initialize();
  await host.dialog.work(host.cx);
  assert.equal(existsSync(repo.linked), false);
  assert.equal(await git(repo.main, "rev-parse", "refs/heads/feature/topic"), commit);
  assert.match(host.dialog.error, /Worktree removed, but local branch feature\/topic was kept/);
  assert.match(host.dialog.error, /not fully merged/);
  assert.equal(host.dialog.removed, true);
  assert.equal(checkboxIn(host.dialog.render(host.cx)), null);
  assert.deepEqual(host.closed, []);
  const count = host.calls.length;
  await host.dialog.work(host.cx);
  host.dialog.go(host.cx);
  assert.equal(host.calls.length, count);
});

test("squash merging does not silently force-delete a branch Git considers unmerged", async t => {
  const repo = await repository(t, { unmerged: true });
  await git(repo.main, "merge", "--squash", "feature/topic");
  await git(repo.main, "-c", "commit.gpgsign=false", "commit", "-m", "squash topic");
  const host = fixture(repo);
  await host.initialize();
  assert.match(await host.dialog.remove(), /was kept/);
  assert.ok(await git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
  assert.ok(!host.calls.some(call => call.args.includes("-D")));
});

test("a locked or otherwise failed worktree removal never deletes its branch", async t => {
  const repo = await repository(t);
  await git(repo.main, "worktree", "lock", repo.linked);
  const host = fixture(repo);
  await host.initialize();
  assert.notEqual(await host.dialog.remove(), "");
  assert.equal(existsSync(repo.linked), true);
  assert.ok(await git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
  assert.equal(branchDeletes(host).length, 0);
  assert.equal(host.dialog.removed, false);
});

test("branch checked out elsewhere is kept by Git's ordinary deletion safeguard", async t => {
  const repo = await repository(t);
  const elsewhere = join(repo.directory, "another checkout");
  await git(repo.main, "worktree", "add", "--force", elsewhere, "feature/topic");
  const host = fixture(repo);
  await host.initialize();
  assert.match(await host.dialog.remove(), /was kept/);
  assert.equal(existsSync(repo.linked), false);
  assert.equal(existsSync(elsewhere), true);
  assert.ok(await git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
});

test("detached checkout has no branch checkbox and never runs branch deletion", async t => {
  const repo = await repository(t, { detached: true });
  const host = fixture(repo);
  await host.initialize();
  assert.equal(host.dialog.branch, null);
  assert.equal(checkboxIn(host.dialog.render(host.cx)), null);
  assert.equal(await host.dialog.remove(), "");
  assert.equal(existsSync(repo.linked), false);
  assert.equal(branchDeletes(host).length, 0);
});

test("main checkout is protected even when Enter or remove() is called directly", async t => {
  const repo = await repository(t);
  const host = fixture(repo, { spaces: () => [{ id: "test-space", folder: repo.main, machine: null }] });
  await host.initialize();
  const count = host.calls.length;
  await host.dialog.work(host.cx);
  host.dialog.go(host.cx);
  assert.match(await host.dialog.remove(), /main checkout cannot be removed/);
  assert.equal(host.calls.length, count);
  assert.deepEqual(host.actions, []);
  assert.equal(existsSync(repo.main), true);
  assert.equal(checkboxIn(host.dialog.render(host.cx)), null);
});

test("checkout switching branches requires renewed confirmation before any removal", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  await host.initialize();
  await git(repo.linked, "switch", "-c", "replacement");
  assert.match(await host.dialog.remove(), /changed branches/);
  assert.equal(host.dialog.branch, "replacement");
  assert.equal(existsSync(repo.linked), true);
  assert.deepEqual(host.actions, []);
  assert.equal(branchDeletes(host).length, 0);
  assert.equal(await host.dialog.remove(), "");
  await assert.rejects(git(repo.main, "show-ref", "--verify", "refs/heads/replacement"));
  assert.ok(await git(repo.main, "show-ref", "--verify", "refs/heads/feature/topic"));
});

test("dirty changes still require the existing renewed confirmation without resetting the opt-out", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  await host.initialize();
  host.dialog.deleteBranch = false;
  writeFileSync(join(repo.linked, "uncommitted.txt"), "temporary test change\n");
  assert.match(await host.dialog.remove(), /changed since this opened/);
  assert.equal(host.dialog.deleteBranch, false);
  assert.equal(existsSync(repo.linked), true);
  assert.equal(branchDeletes(host).length, 0);
});

test("remote removal and branch deletion retain the target machine", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  Object.assign(host.dialog, {
    repo: await host.context.repoOf(repo.linked, "remote-fixture"),
    on: "remote-fixture", branch: "feature/topic", deleteBranch: true, dirty: false, unpushed: [], removed: false,
  });
  assert.equal(await host.dialog.remove(), "");
  assert.ok(host.calls.every(call => call.options.on === "remote-fixture"));
  assert.equal(branchDeletes(host).length, 1);
});

test("a branch prop never skips removal confirmation during init", async t => {
  const repo = await repository(t);
  const host = fixture(repo);
  host.setProps({ action: "remove", space: "test-space", branch: "feature/topic", overlay: "remove-dialog" });
  await host.initialize();
  assert.equal(existsSync(repo.linked), true);
  assert.deepEqual(host.actions, []);
  assert.equal(branchDeletes(host).length, 0);
});
