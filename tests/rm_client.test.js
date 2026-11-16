"use strict";
const assert = require("node:assert/strict");
const {test} = require("node:test");
const {RMClient} = require("../ai_rm/rm-client.js");

const reply = (status, body) => ({ok: status < 400, status, json: async () => body});

test("uncertain retry keeps exact URL, token, version, ID and body", async () => {
    const calls = [];
    const client = new RMClient(async (path, options) => {
        calls.push({path, ...options});
        if (calls.length === 1) throw new Error("connection lost after commit");
        return reply(200, {session_id: "session-1", state_version: 4});
    }, () => "fixed-id");
    await assert.rejects(client.command("/v1/rm/sessions/session-1/turns", "owner-token", 3, {text: "stop"}));
    await assert.rejects(client.command("/different", "owner-token", 5, {}), /uncertain/);
    await assert.rejects(client.retry("other-token"), /original role token/);
    const result = await client.retry("owner-token");
    assert.equal(result.state_version, 4);
    assert.equal(calls.length, 2);
    assert.equal(calls[0].path, calls[1].path);
    assert.equal(calls[0].body, calls[1].body);
    assert.deepEqual(JSON.parse(calls[0].body), {text: "stop", command_id: "fixed-id", expected_version: 3});
    assert.equal(calls[1].headers.Authorization, "Bearer owner-token");
    assert.equal(client.pending, null);
});

test("definite stale rejection clears retry but never silently resubmits", async () => {
    let calls = 0;
    const client = new RMClient(async () => {
        calls++;
        return reply(409, {error: {code: "STALE_DRAFT", message: "Reload"}});
    }, () => "id");
    await assert.rejects(client.command("/draft/approve", "rm-token", 2, {}), /STALE_DRAFT/);
    assert.equal(client.pending, null);
    assert.equal(calls, 1);
});

test("503 and malformed responses remain uncertain without automatic retry", async () => {
    for (const response of [reply(503, {error: {code: "UNAVAILABLE", message: "Retry same ID"}}), {ok: true, json: async () => {throw new Error("truncated JSON");}}]) {
        let calls = 0;
        const client = new RMClient(async () => { calls++; return response; }, () => "id");
        await assert.rejects(client.command("/turns", "token", 0, {}));
        assert.ok(client.pending);
        assert.equal(calls, 1);
    }
});

test("safety executor can interrupt while a normal command is unresolved", async () => {
    const normal = new RMClient(async () => {throw new Error("lost");}, () => "normal-id");
    await assert.rejects(normal.command("/turns", "customer", 2, {text: "savings"}));
    const safety = new RMClient(async (path, options) => {
        assert.equal(JSON.parse(options.body).text, "stop");
        return reply(200, {status: "COMPLETED"});
    }, () => "stop-id");
    assert.equal((await safety.command("/turns", "customer", 2, {text: "stop"})).status, "COMPLETED");
    assert.ok(normal.pending);
});

test("GET uses authorization and no-store without creating a command", async () => {
    const client = new RMClient(async (path, options) => {
        assert.equal(options.method, "GET");
        assert.equal(options.body, undefined);
        assert.equal(options.cache, "no-store");
        return reply(200, {sessions: []});
    });
    assert.deepEqual(await client.request("/v1/rm/sessions", "rm-token"), {sessions: []});
    assert.equal(client.pending, null);
});

test("upload posts audio bytes with command headers and does not create an uncertain command", async () => {
    const bytes = new Uint8Array([82, 73, 70, 70]);
    const client = new RMClient(async (path, options) => {
        assert.equal(path, "/v1/rm/sessions/sid/recordings/rid/upload");
        assert.equal(options.method, "POST");
        assert.equal(options.headers.Authorization, "Bearer owner-token");
        assert.equal(options.headers["Content-Type"], "audio/wav");
        assert.equal(options.headers["X-RM-Command-ID"], "up-1");
        assert.equal(options.headers["X-RM-Expected-Version"], "4");
        assert.deepEqual(options.body, bytes);
        return reply(202, {recording_id: "rid", job_id: "job-1"});
    });
    const result = await client.upload("/v1/rm/sessions/sid/recordings/rid/upload", "owner-token", bytes,
                                       {"X-RM-Command-ID": "up-1", "X-RM-Expected-Version": "4"});
    assert.equal(result.job_id, "job-1");
    assert.equal(client.pending, null);
});

test("upload surfaces definite server rejection without leaving pending state", async () => {
    const client = new RMClient(async () => reply(409, {error: {code: "STALE_RECORDING", message: "Expired"}}));
    await assert.rejects(client.upload("/upload", "token", new Uint8Array([1])), /STALE_RECORDING/);
    assert.equal(client.pending, null);
});

test("default browser transport never invokes fetch with an RMClient receiver", async () => {
    const original = globalThis.fetch;
    const methods = [];
    globalThis.fetch = async function (path, options) {
        assert.equal(this, undefined, "browser fetch must not receive the client instance as its receiver");
        methods.push(options.method);
        return reply(200, {accepted: true});
    };
    try {
        const client = new RMClient();
        assert.deepEqual(await client.request("/sessions", "synthetic-token"), {accepted: true});
        assert.deepEqual(await client.upload("/upload", "synthetic-token", new Uint8Array([1])), {accepted: true});
        assert.deepEqual(methods, ["GET", "POST"]);
    } finally {
        globalThis.fetch = original;
    }
});
