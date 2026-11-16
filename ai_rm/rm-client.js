"use strict";

class RMClient {
    constructor(transport = (...args) => fetch(...args), makeId = () => crypto.randomUUID()) {
        this.transport = transport;
        this.makeId = makeId;
        this.pending = null;
    }

    async request(path, token, body) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await this.transport(path, {
                method: body === undefined ? "GET" : "POST",
                headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
                body, signal: controller.signal, cache: "no-store"
            });
            const result = await response.json();
            if (!response.ok) {
                const error = new Error((result.error?.code || "HTTP_ERROR") + ": " + (result.error?.message || "Request failed"));
                error.definite = response.status >= 400 && response.status < 500;
                throw error;
            }
            return result;
        } finally {
            clearTimeout(timeout);
        }
    }

    async command(path, token, version, fields) {
        if (this.pending) throw new Error("Resolve the uncertain command with its original credentials before sending another command.");
        this.pending = {path, token, body: JSON.stringify({...fields, command_id: this.makeId(), expected_version: version})};
        return this.retry(token);
    }

    async retry(token) {
        const pending = this.pending;
        if (!pending || pending.token !== token) throw new Error("Exact retry requires the original role token.");
        try {
            const result = await this.request(pending.path, token, pending.body);
            this.pending = null;
            return result;
        } catch (error) {
            if (error.definite) this.pending = null;
            throw error;
        }
    }

    async upload(path, token, bytes, headers = {}) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await this.transport(path, {
                method: "POST",
                headers: {Authorization: "Bearer " + token, "Content-Type": "audio/wav", ...headers},
                body: bytes, signal: controller.signal, cache: "no-store"
            });
            const result = await response.json();
            if (!response.ok) {
                const error = new Error((result.error?.code || "HTTP_ERROR") + ": " + (result.error?.message || "Upload failed"));
                error.definite = response.status >= 400 && response.status < 500;
                throw error;
            }
            return result;
        } finally {
            clearTimeout(timeout);
        }
    }
}

if (typeof module !== "undefined") module.exports = {RMClient};
