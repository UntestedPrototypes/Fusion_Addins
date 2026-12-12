// Set AFFiNE's per-page width ("Full width" in the page menu) for given docs.
//
//   node page_width.mjs <affine-mcp-server/dist/index.js> set <fullWidth|standard> <docId>...
//   node page_width.mjs <affine-mcp-server/dist/index.js> dump
//
// affine-mcp-server has no tool for this setting. AFFiNE keeps it as
// `pageWidth` in the workspace's docProperties sub-document (the same record
// that holds `journal`, which the server's set_doc_journal tool writes). This
// script reuses the installed server's own config, login and sync code, and
// changes only the `pageWidth` (and, if missing, `id`) field of those records.
// Prints one JSON line.
import path from "path";
import { pathToFileURL } from "url";

const [serverJs, mode, ...rest] = process.argv.slice(2);
const dist = path.dirname(serverJs);
const mod = (p) => import(pathToFileURL(path.join(dist, p)).href);

const out = (o) => { process.stdout.write(JSON.stringify(o) + "\n"); };

try {
    await mod("nodeRuntime.js");
    const Y = await import(pathToFileURL(path.join(dist, "..", "node_modules", "yjs", "dist", "yjs.mjs")).href);
    const { loadConfig } = await mod("config.js");
    const { GraphQLClient } = await mod("graphqlClient.js");
    const { AuthSession } = await mod("authSession.js");
    const { resolveConfiguredAuth } = await mod("util/configuredAuth.js");
    const ws = await mod("ws.js");

    const config = loadConfig();
    const workspaceId = config.defaultWorkspaceId;
    if (!workspaceId) throw new Error("No workspace configured (affine-mcp login).");
    const auth = resolveConfiguredAuth(config);
    const session = new AuthSession({
        baseUrl: config.baseUrl, bearer: auth.apiToken, cookie: auth.cookie,
        email: auth.apiToken || auth.cookie ? undefined : auth.email,
        password: auth.apiToken || auth.cookie ? undefined : auth.password,
        headers: auth.headers,
    });
    const gql = new GraphQLClient({
        endpoint: config.graphqlEndpoint, baseUrl: config.baseUrl,
        headers: { ...(config.headers || {}) }, authProvider: () => session.ready(),
    });
    const { endpoint, cookie, bearer } = await gql.getConnectionAuth();
    const socket = await ws.connectWorkspaceSocket(ws.wsUrlFromGraphQLEndpoint(endpoint), cookie, bearer);
    const guid = `db$${workspaceId}$docProperties`;
    try {
        await ws.joinWorkspace(socket, workspaceId);
        const snap = await ws.loadDoc(socket, workspaceId, guid);
        const doc = new Y.Doc();
        if (snap.missing) Y.applyUpdate(doc, Buffer.from(snap.missing, "base64"));
        if (mode === "dump") {
            const widths = {};
            for (const key of doc.share.keys()) {
                const w = doc.getMap(key).get("pageWidth");
                if (w !== undefined) widths[key] = w;
            }
            out({ ok: true, widths });
        } else if (mode === "set") {
            const [width, ...ids] = rest;
            if (!["fullWidth", "standard"].includes(width) || !ids.length) throw new Error("usage: set <fullWidth|standard> <docId>...");
            const before = Y.encodeStateVector(doc);
            const changed = [];
            doc.transact(() => {
                for (const id of ids) {
                    const rec = doc.getMap(id);
                    const existing = rec.get("id");
                    if (existing !== undefined && existing !== null && existing !== "" && existing !== id) continue;
                    if (rec.get("pageWidth") === width && existing === id) continue;
                    if (existing !== id) rec.set("id", id);
                    rec.set("pageWidth", width);
                    changed.push(id);
                }
            });
            if (changed.length) {
                const update = Buffer.from(Y.encodeStateAsUpdate(doc, before)).toString("base64");
                await ws.pushDocUpdate(socket, workspaceId, guid, update);
            }
            out({ ok: true, changed });
        } else {
            throw new Error("mode must be set or dump");
        }
        doc.destroy();
    } finally {
        socket.disconnect();
    }
    process.exit(0);
} catch (e) {
    out({ ok: false, error: e instanceof Error ? e.message : String(e) });
    process.exit(1);
}
