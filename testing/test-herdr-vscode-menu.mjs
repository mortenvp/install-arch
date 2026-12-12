import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import test from "node:test";

const source = readFileSync(new URL("../patches/herdr-worktrees/mods/wt-menu/main.js", import.meta.url), "utf8")
  .replace(/^import .+;\n/gm, "")
  .replace(/export default class (\w+) extends View/, "globalThis.Menu = class $1 extends View");

function host(overrides = {}) {
  const calls = [], closed = [], notices = [];
  const context = vm.createContext({
    View: class {},
    spaces: () => [{ id: "clicked", folder: "/saved/project", machine: null, tabs: [{ id: "clicked-tab" }] }],
    panes: () => [],
    agents: () => [],
    props: () => ({ tab: "space", target: { id: "clicked" }, overlay: "context-menu" }),
    focused: () => { throw new Error("Must never target the focused space"); },
    exec: async (command, args, options) => {
      calls.push({ command, args: Array.from(args), options });
      return { code: command === "git" ? 128 : 0, stdout: "", stderr: "" };
    },
    hc: async () => { throw new Error("Local spaces must not query SSH machines"); },
    closeOverlay: id => closed.push(id),
    notify: notice => notices.push(notice),
    ...overrides,
  });
  vm.runInContext(source, context);
  return { context, calls, closed, notices };
}

const plain = value => JSON.parse(JSON.stringify(value));

test("space menu always exposes the action, even without Git, at a stable index", () => {
  const { context } = host();
  for (const git of [null, "main", "linked"]) {
    const items = context.items({ tab: "space", target: { id: "clicked" } }, git);
    assert.deepEqual(plain(items[1]), ["Open in VS Code", "space.vscode", { id: "clicked" }]);
    assert.equal(items.at(-1)[1], "space.close");
  }
  for (const tab of ["tab", "global"]) {
    assert.ok(!context.items({ tab }, null).some(item => item[1] === "space.vscode"));
  }
});

test("opens the clicked inactive space's live checkout, not the focused space or main checkout", async () => {
  const calls = [];
  const { context } = host({
    spaces: () => [
      { id: "active", active: true, folder: "/wrong", tabs: [{ id: "active-tab" }] },
      { id: "clicked", active: false, folder: "/stale", machine: null, tabs: [{ id: "clicked-tab" }] },
    ],
    panes: () => [
      { tab: "active-tab", cwd: "/wrong/live" },
      { tab: "clicked-tab", cwd: "/repo.worktrees/feature/nested" },
    ],
    exec: async (command, args, options) => {
      calls.push({ command, args: Array.from(args), options: plain(options ?? null) });
      return { code: 0, stdout: command === "git" ? "/repo.worktrees/feature\n" : "", stderr: "" };
    },
  });
  await context.openInCode("clicked");
  assert.equal(calls[0].options.cwd, "/repo.worktrees/feature/nested");
  assert.equal(calls[0].options.on, null);
  assert.deepEqual(calls[1], {
    command: "code", args: ["--new-window", "--", "/repo.worktrees/feature"], options: null,
  });
});

test("non-Git spaces fall back to their stored folder without shell interpolation", async () => {
  const folder = "/a project/it's #1; $(not-a-command)";
  const { context, calls } = host({
    spaces: () => [{ id: "clicked", folder, machine: null, tabs: [] }],
  });
  await context.openInCode("clicked");
  assert.deepEqual(calls.at(-1).args, ["--new-window", "--", folder]);
  assert.equal(calls.at(-1).command, "code");
  assert.equal(calls.at(-1).options, undefined);
});

test("remote checkout launches local VS Code with the machine's actual SSH target", async () => {
  const calls = [];
  const folder = "/remote/project.worktrees/feature å/#1?it's (new)";
  const target = "DevUser@BuildHost.example";
  const { context } = host({
    spaces: () => [{ id: "clicked", machine: "friendly-name", folder, tabs: [] }],
    hc: async args => {
      assert.deepEqual(Array.from(args), ["machine", "ls", "--json"]);
      return { code: 0, stdout: JSON.stringify({ machines: [{ name: "friendly-name", target, via: false }] }) };
    },
    exec: async (command, args, options) => {
      calls.push({ command, args: Array.from(args), options });
      return { code: command === "git" ? 128 : 0, stdout: "", stderr: "" };
    },
  });
  await context.openInCode("clicked");
  assert.equal(calls[0].options.on, "friendly-name");
  assert.equal(calls[1].command, "code");
  assert.equal(calls[1].options, undefined, "code must never run on the remote machine");
  assert.deepEqual(calls[1].args.slice(0, 2), ["--new-window", "--folder-uri"]);
  const uri = new URL(calls[1].args[2]);
  assert.equal(uri.protocol, "vscode-remote:");
  const encoded = uri.hostname.slice("ssh-remote+".length);
  assert.deepEqual(JSON.parse(Buffer.from(encoded, "hex").toString("utf8")), { hostName: target });
  assert.equal(decodeURIComponent(uri.pathname), folder);
  assert.equal(uri.search, "");
  assert.equal(uri.hash, "");
});

test("URI encoding preserves UTF-8 SSH aliases, Windows drive paths and Unix backslashes", () => {
  const { context } = host();
  const target = "Høst.example";
  const uri = new URL(context.remoteFolderUri("C:\\work tree\\project", target));
  assert.equal(decodeURIComponent(uri.pathname), "/C:/work tree/project");
  assert.equal(JSON.parse(Buffer.from(uri.hostname.slice(11), "hex").toString("utf8")).hostName, target);
  const unix = new URL(context.remoteFolderUri("/home/project\\name", "dev.example"));
  assert.equal(decodeURIComponent(unix.pathname), "/home/project\\name");
});

test("missing or relay-only SSH targets never start a misleading local workspace", async () => {
  for (const machine of [null, { target: "" }, { target: "bad host" }, { target: "relay.example", via: true }]) {
    const { context, calls } = host({
      spaces: () => [{ id: "clicked", machine: "remote", folder: "/project", tabs: [] }],
      hc: async () => ({ code: 0, stdout: JSON.stringify({ machines: machine ? [{ name: "remote", ...machine }] : [] }) }),
    });
    await assert.rejects(context.openInCode("clicked"), /No direct SSH target/);
    assert.ok(!calls.some(call => call.command === "code"));
  }
});

test("failed SSH metadata queries propagate without launching an editor", async () => {
  const { context, calls } = host({
    spaces: () => [{ id: "clicked", machine: "remote", folder: "/project", tabs: [] }],
    hc: async () => ({ code: 1, stderr: "machine query failed" }),
  });
  await assert.rejects(context.openInCode("clicked"), /machine query failed/);
  assert.ok(!calls.some(call => call.command === "code"));
});

test("deleted spaces and spaces without folders do not fall back to the active space", async () => {
  for (const spaces of [[], [{ id: "clicked", folder: "", tabs: [] }]]) {
    const { context, calls } = host({ spaces: () => spaces });
    await assert.rejects(context.openInCode("clicked"), /no longer available|no folder yet/);
    assert.equal(calls.length, 0);
  }
});

test("failed or missing code commands produce actionable errors", async () => {
  for (const missing of [false, true]) {
    const { context } = host({
      exec: async command => {
        if (command === "git") return { code: 128, stdout: "", stderr: "" };
        if (missing) throw new Error("not found");
        return { code: 1, stdout: "", stderr: "VS Code launch failed" };
      },
    });
    await assert.rejects(context.openInCode("clicked"), missing ? /PATH/ : /VS Code launch failed/);
  }
});

test("menu stays alive during launch, prevents duplicate clicks, then closes", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  let launches = 0, task;
  const { context, closed, notices } = host({
    exec: async command => {
      if (command === "git") return { code: 128, stdout: "", stderr: "" };
      launches++;
      return pending;
    },
  });
  const menu = new context.Menu();
  menu.git = null;
  const cx = { notify() {}, spawn(callback) { task = callback(); } };
  menu.choose(1, cx);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(launches, 1);
  assert.deepEqual(closed, []);
  menu.choose(1, cx);
  assert.equal(launches, 1);
  finish({ code: 0, stdout: "", stderr: "" });
  await task;
  assert.deepEqual(closed, ["context-menu"]);
  assert.deepEqual(notices, []);
});

test("menu surfaces launch errors as a notification and closes only its own popup", async () => {
  const { context, closed, notices } = host({ spaces: () => [] });
  const menu = new context.Menu();
  let task;
  menu.choose(1, { notify() {}, spawn(callback) { task = callback(); } });
  await task;
  assert.equal(notices.length, 1);
  assert.equal(notices[0].level, "error");
  assert.match(notices[0].body, /no longer available/);
  assert.deepEqual(closed, ["context-menu"]);
});
