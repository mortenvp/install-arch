// Modified from herdr-app v0.1.14 (Apache-2.0): WT worktrees, VS Code and agent references.
// Context menus (Herdr's items). Opened as a popup with
// props { tab: "pane" | "tab" | "space" | "global", target }.
// ↑/↓ move, Enter runs, Esc closes. An item is [label, command, args];
// a command "worktree" opens the worktree dialog instead.

import { View, div, svg } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { run, props, closeOverlay, openOverlay, theme, keys, terminals, spaces, panes, agents, exec, hc, notify } from "herdr";

// Where a space is now: its first terminal's live folder, else where it was made.
function place(s) {
  const tabs = new Set((s.tabs ?? []).map((c) => c.id));
  return panes().find((p) => tabs.has(p.tab) && p.cwd)?.cwd || s.folder;
}

// A space's checkout: "main" (a repo's own), "linked" (a worktree), or null.
async function checkout(folder, on) {
  const top = await exec("git", ["rev-parse", "--show-toplevel"], { cwd: folder, on });
  const common = await exec("git", ["rev-parse", "--path-format=absolute", "--git-common-dir"], { cwd: folder, on });
  if (top.code !== 0 || common.code !== 0) return null;
  return common.stdout.trim() === `${top.stdout.trim()}/.git` ? "main" : "linked";
}

// Encode a remote folder without turning its spaces, # or ? into URI syntax.
function remoteFolderUri(folder, host) {
  // VS Code lowercases authorities. Hex JSON also preserves case-sensitive SSH aliases.
  const authority = encodeURIComponent(JSON.stringify({ hostName: host }))
    .replace(/%([0-9A-F]{2})|([^%])/g, (_match, byte, char) =>
      (byte ?? char.charCodeAt(0).toString(16).padStart(2, "0")).toLowerCase());
  const slashed = /^[A-Za-z]:(?:[\\/]|$)/.test(folder) ? folder.replace(/\\/g, "/") : folder;
  const drive = slashed.match(/^([A-Za-z]):(\/.*)?$/);
  const encode = text => encodeURIComponent(text).replace(/[!'()*]/g, char =>
    `%${char.charCodeAt(0).toString(16).toUpperCase()}`);
  const path = drive
    ? `/${drive[1]}:${(drive[2] ?? "/").split("/").map(encode).join("/")}`
    : slashed.split("/").map(encode).join("/");
  return `vscode-remote://ssh-remote+${authority}${path}`;
}

async function openInCode(id) {
  // Never use focused(): right-clicking an inactive space must open that space.
  const space = spaces().find(s => s.id === id);
  if (!space) throw new Error("This space is no longer available.");
  let folder = place(space);
  if (!folder) throw new Error("This space has no folder yet.");
  // Open the checkout, not a nested terminal directory or a different main worktree.
  const root = await exec("git", ["rev-parse", "--show-toplevel"], { cwd: folder, on: space.machine, timeout: 5000 }).catch(() => null);
  if (root?.code === 0 && root.stdout.trim()) folder = root.stdout.trim();
  let args = ["--new-window", "--", folder];
  if (space.machine) {
    const result = await hc(["machine", "ls", "--json"]);
    if (result.code !== 0) throw new Error(result.stderr.trim() || "Could not read Herdr's SSH machines.");
    const machine = (JSON.parse(result.stdout).machines ?? []).find(m => m.name === space.machine);
    if (!machine || machine.via || !machine.target || /\s/.test(machine.target))
      throw new Error(`No direct SSH target for ${space.machine}. VS Code Remote - SSH needs a directly accessible SSH host.`);
    args = ["--new-window", "--folder-uri", remoteFolderUri(folder, machine.target)];
  }
  // No `on`: even for remote spaces, the editor must start on this computer.
  const result = await exec("code", args).catch(error => {
    throw new Error(`Could not start the local code command. Install VS Code and make code available on PATH. ${error?.message ?? error}`);
  });
  if (result.code !== 0) throw new Error(result.stderr.trim() || `VS Code exited with ${result.code}.`);
}

// Only reported agents, never a shell or a hidden helper belonging to this tab.
function referenceTargets(p) {
  const target = p?.target ?? {};
  if (p?.tab !== "pane" && p?.tab !== "tab") return [];
  const addresses = p.tab === "pane" ? [target.terminal]
    : panes().filter(pane => pane.tab === target.id).map(pane => pane.terminal);
  const reported = new Map(agents().map(agent => [agent.address, agent]));
  return [...new Set(addresses)].map(address => reported.get(address)).filter(Boolean);
}

const shellQuote = text => `'${text.replace(/'/g, "'\\''")}'`;

async function hcJson(args) {
  const result = await hc(args);
  if (result.code !== 0) throw new Error(result.stderr?.trim() || "Could not read Herdr's core metadata.");
  return JSON.parse(result.stdout);
}

async function agentReference(addresses) {
  const selected = addresses.map(address => agents().find(agent => agent.address === address));
  if (!selected.length || selected.some(agent => !agent)) throw new Error("This agent is no longer available.");
  const source = (await hcJson(["server", "status", "--json"])).core;
  if (!source?.id) throw new Error("Herdr did not report the source core's identity.");
  const remote = addresses.some(address => address.includes("/"))
    ? (await hcJson(["machine", "ls", "--json"])).machines ?? [] : [];
  const entries = selected.map(agent => {
    const slash = agent.address.lastIndexOf("/");
    const machine = slash < 0 ? null : agent.address.slice(0, slash);
    const terminal = agent.address.slice(slash + 1);
    const core = machine ? remote.find(item => item.name === machine) : source;
    if (!core?.id) throw new Error(`Could not identify the core for ${agent.address}.`);
    const address = shellQuote(agent.address);
    return [
      `Agent: ${JSON.stringify(agent.program?.name ?? agent.app ?? "Agent")}`,
      `Terminal ID: ${JSON.stringify(terminal)}`,
      `Target core: ${JSON.stringify(core.name ?? machine)} (id: ${core.id})`,
      `Address from source core: ${JSON.stringify(agent.address)}`,
      `Inspect: hc get ${address}`,
      `Read: hc read --lines 80 ${address}`,
      `Message when idle (submits Enter): hc send --if idle ${address} 'YOUR MESSAGE'`,
    ].join("\n");
  });
  // Metadata lookups are async: don't copy an agent that exited meanwhile.
  const live = new Set(agents().map(agent => agent.address));
  if (addresses.some(address => !live.has(address))) throw new Error("This agent is no longer available.");
  return [
    `Herdr agent reference${entries.length > 1 ? "s" : ""} (herdr-core terminals, not Claude/Pi session IDs)`,
    `Source core for these addresses: ${JSON.stringify(source.name)} (id: ${source.id})`,
    "", entries.join("\n\n"), "",
    "On a different core, use hc machine ls --json to match the target core ID and use that machine's name/<terminal-id> address. Aliases are core-local; never reuse an unrelated bare terminal ID.",
    "See hc --skill for messaging. Do not use --force to bypass permission prompts.",
  ].join("\n");
}

function items(p, git) {
  p = p ?? {};
  const tg = p.target ?? {};
  const targets = referenceTargets(p);
  const copy = targets.length ? [[targets.length === 1 ? "Copy agent reference" : "Copy agent references", "agent.copy-reference", { addresses: targets.map(agent => agent.address) }]] : [];
  switch (p.tab) {
    case "pane": {
      // A kept sub-agent can go back under its parent, still running.
      const all = terminals();
      const term = all.find((t) => t.address === tg.terminal);
      const parent = term?.parent && all.find((t) => t.address === term.parent);
      // Once they go to the program, Shift+right-click still opens this menu.
      const toProgram = term?.labels?.["herdr.right-click"] === "program";
      // A terminal shown outside a tab (a layout terminal block, a window) has
      // no pane to split, zoom or close: its pane is the block's id.
      const inTab = panes().some((pane) => pane.pane === tg.pane);
      return [
        ...(inTab
          ? [
              ["Split right", "pane.split", { direction: "right", pane: tg.pane }],
              ["Split down", "pane.split", { direction: "down", pane: tg.pane }],
              ["Zoom", "pane.zoom", { pane: tg.pane }],
            ]
          : []),
        ...copy,
        ...(term
          ? [
              toProgram
                ? ["Use Herdr right-click menu", "terminal.right_click", { terminal: term.address, to: "menu" }]
                : ["Send right-clicks to pane", "terminal.right_click", { terminal: term.address, to: "program" }],
            ]
          : []),
        ...(parent ? [[`Send back to ${parent.name || parent.address}`, "terminal.park", { terminal: term.address }]] : []),
        ...(inTab ? [["Close pane", "pane.close", { pane: tg.pane }]] : []),
      ];
    }
    case "tab":
      return [
        ["Rename", "tab.rename", { id: tg.id }],
        ...copy,
        ["New tab", "tab.new", { space: tg.space }],
        ["Close", "tab.close", { id: tg.id }],
      ];
    case "space":
      return [
        ["Rename", "space.rename", { id: tg.id }],
        ["Open in VS Code", "space.vscode", { id: tg.id }],
        ...(git ? [["New worktree", "worktree", { space: tg.id, action: "new" }], ["Open worktree", "worktree", { space: tg.id, action: "open" }]] : []),
        ...(git === "linked" ? [["Remove worktree", "worktree", { space: tg.id, action: "remove" }]] : []),
        ["Close", "space.close", { id: tg.id }],
      ];
    default:
      return [
        ["New space", "space.new", {}],
        ["Keybinds", "app.help", {}],
        ["Theme: graphite", "app.theme", { name: "graphite" }],
        ["Theme: ink", "app.theme", { name: "ink" }],
        ["Theme: moss", "app.theme", { name: "moss" }],
        ["Theme: atom one dark", "app.theme", { name: "atom-one-dark" }],
      ];
  }
}

function menuIcon(command) {
  if (command === "agent.copy-reference") return "mods/workspace-chrome/layers.svg";
  if (command === "space.vscode") return "mods/workspace-chrome/file-text.svg";
  const name = command.endsWith(".close") ? "x" : command.endsWith(".rename") ? "square-pen" : command.endsWith(".new") ? "plus" : command === "worktree" ? "git-branch" : command === "app.help" ? "terminal" : command === "app.theme" ? "settings" : command === "pane.split" ? "panel-right" : command === "pane.zoom" ? "square" : "terminal";
  return `mods/workspace-chrome/${name}.svg`;
}

// The key bound to a command, for the hint on the right.
function shortcut(name, args) {
  // `pane.split:right` binds pane.split with { direction: "right" }.
  const value = args && Object.values(args)[0];
  const k = keys().find((b) => b.section === "global" && (b.action === name || b.action === `${name}:${value}`));
  return k ? k.keys : "";
}

export default class Menu extends View {
  init(_props, cx) {
    this.at = 0;
    this.git = null;
    this.handle = cx.focus_handle();
    this.handle.focus();
    const p = props();
    const space = p?.tab === "space" && spaces().find((s) => s.id === p.target?.id);
    const folder = space && place(space);
    if (folder)
      cx.spawn(async (cx) => {
        this.git = await checkout(folder, space.machine).catch(() => null);
        cx.notify();
      });
  }

  choose(i, cx) {
    if (this.openingCode || this.copyingReference) return;
    const it = items(props(), this.git)[i];
    if (!it) return;
    if (it[1] === "agent.copy-reference") {
      this.copyingReference = true;
      cx.notify();
      const overlay = props()?.overlay;
      cx.spawn(async (cx) => {
        try {
          const text = await agentReference(it[2].addresses);
          cx.write_to_clipboard(text);
          notify({ title: it[2].addresses.length === 1 ? "Copied Herdr agent reference" : "Copied Herdr agent references", level: "success" });
        } catch (error) {
          notify({ title: "Couldn't copy agent reference", body: String(error?.message ?? error), level: "error" });
        } finally {
          closeOverlay(overlay);
        }
      });
      return;
    }
    if (it[1] === "space.vscode") {
      this.openingCode = true;
      cx.notify();
      const overlay = props()?.overlay;
      // Keep this copy alive until exec finishes; closing first cancels its tasks.
      cx.spawn(async () => {
        try {
          await openInCode(it[2].id);
        } catch (error) {
          notify({ title: "Couldn't open VS Code", body: String(error?.message ?? error), level: "error" });
        } finally {
          closeOverlay(overlay);
        }
      });
      return;
    }
    closeOverlay(props()?.overlay);
    if (it[1] === "worktree") openOverlay({ mod: "wt-worktree", kind: "dialog", ...(it[2].action === "open" ? { width: 560, height: 480 } : { width: 440, height: it[2].action === "remove" ? 360 : 260 }), props: it[2] });
    else run(it[1], it[2]);
  }

  render(cx) {
    const t = theme();
    const list = items(props(), this.git);
    return v_flex()
      .id("menu")
      .track_focus(this.handle)
      .w_full()
      .min_h(0)
      .p(5)
      .bg(t.popover)
      .text_size(12.8)
      .on_key_down((e, cx) => {
        if (e.key === "down") this.at = (this.at + 1) % list.length;
        else if (e.key === "up") this.at = (this.at + list.length - 1) % list.length;
        else if (e.key === "enter") this.choose(this.at, cx);
        else if (e.key === "escape") closeOverlay(props().overlay);
        else return;
        cx.notify();
      })
      .children(
        list.map((it, i) =>
          v_flex()
            .when(i > 0 && (it[1].endsWith(".close") || it[1] === "app.help" || (it[1] === "app.theme" && list[i - 1][1] !== "app.theme")), el => el.child(div().mx(7).my(4).h(1).bg(t.border)))
            .child(h_flex()
            .id(`mi-${i}`)
            .h(31)
            .px(8)
            .gap(9)
            .rounded(7)
            .items_center()
            .justify_between()
            .text_color(t.foreground)
            .when(i === this.at, (el) => el.bg(t.selected))
            .hover((s) => s.bg(t.hover))
            .on_click((_e, cx) => this.choose(i, cx))
            .child(svg(menuIcon(it[1])).size(14).flex_none().text_color(t.muted))
            .child(div().flex_1().child(this.copyingReference && it[1] === "agent.copy-reference" ? "Copying reference…" : this.openingCode && it[1] === "space.vscode" ? "Opening VS Code…" : it[0]))
            .child(div().text_size(11).text_color(t.dim).child(shortcut(it[1], it[2])))),
        ),
      );
  }
}
