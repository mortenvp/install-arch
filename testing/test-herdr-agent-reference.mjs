import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import test from "node:test";

const source = readFileSync(new URL("../patches/herdr-worktrees/mods/wt-menu/main.js", import.meta.url), "utf8")
  .replace(/^import .+;\n/gm, "")
  .replace(/export default class (\w+) extends View/, "globalThis.Menu = class $1 extends View");
const agent = (address = "t7") => ({ address, app: "pi", program: { name: "Pi", agent: true } });

function host(overrides = {}) {
  const calls = [], clipboard = [], closed = [], notices = [], tasks = [];
  const context = vm.createContext({
    View: class {},
    agents: () => [agent()],
    panes: () => [{ pane: "clicked-pane", tab: "clicked-tab", terminal: "t7" }],
    terminals: () => [{ address: "t7", state: "live" }],
    props: () => ({ tab: "pane", target: { pane: "clicked-pane", terminal: "t7" }, overlay: "clicked-menu" }),
    focused: () => { throw new Error("Never use the currently focused agent"); },
    hc: async args => {
      calls.push(Array.from(args));
      if (args[0] === "server") return { code: 0, stdout: JSON.stringify({ core: { id: "source-core-id", name: "source-host" } }) };
      if (args[0] === "machine") return { code: 0, stdout: JSON.stringify({ machines: [{ name: "dev", id: "remote-core-id" }] }) };
      throw new Error("Copying must not send messages or type keys");
    },
    exec: () => { throw new Error("Clipboard must use the native API, not shell programs"); },
    run: () => { throw new Error("Copying must not run app/terminal commands"); },
    closeOverlay: id => closed.push(id),
    notify: notice => notices.push(notice),
    ...overrides,
  });
  vm.runInContext(source, context);
  const cx = {
    notify() {},
    write_to_clipboard(text) { clipboard.push(text); },
    spawn(callback) { const task = callback(cx); tasks.push(task); return task; },
  };
  const menu = new context.Menu();
  menu.git = null;
  const choose = () => {
    const index = context.items(context.props(), null).findIndex(item => item[1] === "agent.copy-reference");
    assert.notEqual(index, -1, "Expected a copy action");
    menu.choose(index, cx);
    return tasks.at(-1);
  };
  return { context, calls, clipboard, closed, notices, tasks, cx, menu, choose };
}

const addresses = targets => Array.from(targets, item => item.address);

test("pane menu copies the clicked agent, not the focused agent or its parent", () => {
  const { context } = host({
    agents: () => [agent("t1"), agent("t7"), agent("t9")],
    terminals: () => [{ address: "t7", parent: "t1" }, { address: "t1" }],
  });
  assert.deepEqual(addresses(context.referenceTargets(context.props())), ["t7"]);
  const item = context.items(context.props(), null).find(item => item[1] === "agent.copy-reference");
  assert.equal(item[0], "Copy agent reference");
  assert.deepEqual(Array.from(item[2].addresses), ["t7"]);
});

test("the tab menu in the screenshot targets that tab, including inactive tabs", () => {
  const { context } = host({
    agents: () => [agent("t1"), agent("t7"), agent("t9")],
    panes: () => [
      { pane: "elsewhere", tab: "active-tab", terminal: "t1", focused: true },
      { pane: "clicked-pane", tab: "clicked-tab", terminal: "t7", focused: false },
    ],
    props: () => ({ tab: "tab", target: { id: "clicked-tab", space: "clicked-space" } }),
  });
  const items = context.items(context.props(), null);
  assert.equal(items[0][1], "tab.rename");
  assert.equal(items[1][1], "agent.copy-reference");
  assert.deepEqual(Array.from(items[1][2].addresses), ["t7"]);
});

test("multi-agent tabs copy explicit plural references, excluding shells and hidden helpers", () => {
  const { context } = host({
    agents: () => [agent("t7"), agent("t8"), agent("hidden-helper")],
    panes: () => [
      { tab: "tab", terminal: "shell" },
      { tab: "tab", terminal: "t7" },
      { tab: "tab", terminal: "t8" },
      { tab: "tab", terminal: "t7" },
      { tab: "other-tab", terminal: "hidden-helper" },
    ],
  });
  const item = context.items({ tab: "tab", target: { id: "tab" } }, null)
    .find(item => item[1] === "agent.copy-reference");
  assert.equal(item[0], "Copy agent references");
  assert.deepEqual(Array.from(item[2].addresses), ["t7", "t8"]);
});

test("shells, ordinary processes and mod panes are never mislabeled as agents", () => {
  const { context } = host({ agents: () => [] });
  assert.ok(!context.items(context.props(), null).some(item => item[1] === "agent.copy-reference"));
  assert.deepEqual(addresses(context.referenceTargets({ tab: "pane", target: { pane: "mod-pane" } })), []);
  assert.deepEqual(addresses(context.referenceTargets({ tab: "tab", target: { id: "empty-tab" } })), []);
  for (const tab of ["space", "global"]) {
    assert.deepEqual(addresses(context.referenceTargets({ tab })), []);
  }
});

test("local payload explains Herdr identity, core scope and safe messaging commands", async () => {
  const { context, calls } = host();
  const text = await context.agentReference(["t7"]);
  assert.match(text, /^Herdr agent reference \(herdr-core terminals, not Claude\/Pi session IDs\)/);
  assert.match(text, /Source core.*"source-host" \(id: source-core-id\)/);
  assert.match(text, /Agent: "Pi"/);
  assert.match(text, /Terminal ID: "t7"/);
  assert.match(text, /Target core: "source-host" \(id: source-core-id\)/);
  assert.match(text, /Inspect: hc get 't7'/);
  assert.match(text, /Read: hc read --lines 80 't7'/);
  assert.match(text, /hc send --if idle 't7' 'YOUR MESSAGE'/);
  assert.match(text, /submits Enter/);
  assert.match(text, /never reuse an unrelated bare terminal ID/);
  assert.match(text, /Do not use --force to bypass permission prompts/);
  assert.deepEqual(calls, [["server", "status", "--json"]]);
});

test("remote payload preserves the qualified address and identifies the target core", async () => {
  const { context, calls } = host({ agents: () => [agent("dev/t7")] });
  const text = await context.agentReference(["dev/t7"]);
  assert.match(text, /Terminal ID: "t7"/);
  assert.match(text, /Target core: "dev" \(id: remote-core-id\)/);
  assert.match(text, /Address from source core: "dev\/t7"/);
  assert.match(text, /hc send --if idle 'dev\/t7'/);
  assert.deepEqual(calls, [["server", "status", "--json"], ["machine", "ls", "--json"]]);
});

test("payload handles several visible agents without discarding or duplicating targets", async () => {
  const { context, calls } = host({ agents: () => [agent("t7"), agent("dev/t8")] });
  const text = await context.agentReference(["t7", "dev/t8"]);
  assert.match(text, /^Herdr agent references/);
  assert.equal((text.match(/Target core:/g) ?? []).length, 2);
  assert.match(text, /hc get 't7'/);
  assert.match(text, /hc get 'dev\/t8'/);
  assert.equal(calls.length, 2);
});

test("machine aliases are shell-quoted and display names cannot add copied instruction lines", async () => {
  const alias = "dev'box";
  const { context } = host({
    agents: () => [{ ...agent(`${alias}/t7`), program: { name: "Agent\nnot an instruction", agent: true } }],
    hc: async args => ({ code: 0, stdout: JSON.stringify(args[0] === "server"
      ? { core: { id: "source-core-id", name: "source-host" } }
      : { machines: [{ name: alias, id: "remote-core-id" }] }) }),
  });
  const text = await context.agentReference([`${alias}/t7`]);
  assert.ok(text.includes("hc get 'dev'\\''box/t7'"));
  assert.ok(text.includes('Agent: "Agent\\nnot an instruction"'));
  assert.ok(!text.includes("\nnot an instruction"));
});

test("copy uses native clipboard, then confirms and closes only its own menu", async () => {
  const fixture = host();
  await fixture.choose();
  assert.equal(fixture.clipboard.length, 1);
  assert.match(fixture.clipboard[0], /Terminal ID: "t7"/);
  assert.equal(fixture.notices[0].title, "Copied Herdr agent reference");
  assert.equal(fixture.notices[0].level, "success");
  assert.deepEqual(fixture.closed, ["clicked-menu"]);
});

test("metadata failures leave clipboard untouched and show an actionable error", async () => {
  for (const result of [
    { code: 1, stderr: "core metadata unavailable" },
    { code: 0, stdout: "invalid JSON" },
    { code: 0, stdout: "{}" },
  ]) {
    const fixture = host({ hc: async () => result });
    await fixture.choose();
    assert.deepEqual(fixture.clipboard, []);
    assert.equal(fixture.notices[0].level, "error");
    assert.deepEqual(fixture.closed, ["clicked-menu"]);
  }
});

test("unknown remote core is rejected instead of copying an ambiguous ID", async () => {
  const { context } = host({ agents: () => [agent("unknown/t7")] });
  await assert.rejects(context.agentReference(["unknown/t7"]), /Could not identify the core/);
});

test("agents that disappeared or became shells during metadata reads are not copied", async () => {
  let alive = true;
  const fixture = host({
    agents: () => alive ? [agent()] : [],
    hc: async () => {
      alive = false;
      return { code: 0, stdout: JSON.stringify({ core: { id: "source-core-id", name: "source-host" } }) };
    },
  });
  await fixture.choose();
  assert.deepEqual(fixture.clipboard, []);
  assert.match(fixture.notices[0].body, /no longer available/);
  await assert.rejects(fixture.context.agentReference(["t7"]), /no longer available/);
});

test("native clipboard failure is not reported as success", async () => {
  const fixture = host();
  fixture.cx.write_to_clipboard = () => { throw new Error("clipboard unavailable"); };
  await fixture.choose();
  assert.deepEqual(fixture.clipboard, []);
  assert.equal(fixture.notices[0].level, "error");
  assert.match(fixture.notices[0].body, /clipboard unavailable/);
});

test("copy stays alive across async metadata and suppresses duplicate clicks", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  let queries = 0;
  const fixture = host({ hc: async () => { queries++; return pending; } });
  const task = fixture.choose();
  fixture.choose();
  assert.equal(queries, 1);
  assert.deepEqual(fixture.clipboard, []);
  assert.deepEqual(fixture.closed, []);
  finish({ code: 0, stdout: JSON.stringify({ core: { id: "source-core-id", name: "source-host" } }) });
  await task;
  assert.equal(fixture.clipboard.length, 1);
  assert.deepEqual(fixture.closed, ["clicked-menu"]);
});
