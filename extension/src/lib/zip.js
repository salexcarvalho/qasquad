/*
 * Minimal ZIP writer (method "stored", UTF-8 names) and SHA-256 helper for the session export.
 * No dependencies: the browser provides `crypto.subtle`, Node provides it through `webcrypto`.
 * Limits of the classic ZIP format apply (4 GiB per file, 65535 files); larger input is refused.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  const MAX_ENTRIES = 0xffff;
  const MAX_SIZE = 0xffffffff;
  const UTF8_FLAG = 0x0800;
  const UNIX_REGULAR_FILE = (0o100644 << 16) >>> 0;
  const VERSION_MADE_BY = 0x031e;
  const VERSION_NEEDED = 20;
  const LOCAL_SIGNATURE = 0x04034b50;
  const CENTRAL_SIGNATURE = 0x02014b50;
  const END_SIGNATURE = 0x06054b50;
  const LOCAL_HEADER_SIZE = 30;
  const CENTRAL_HEADER_SIZE = 46;
  const END_RECORD_SIZE = 22;

  const CRC_TABLE = (() => {
    const table = new Uint32Array(256);
    for (let n = 0; n < 256; n += 1) {
      let c = n;
      for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      table[n] = c >>> 0;
    }
    return table;
  })();

  function crc32(bytes) {
    let crc = 0xffffffff;
    for (let i = 0; i < bytes.length; i += 1) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
    return (crc ^ 0xffffffff) >>> 0;
  }

  function toBytes(data) {
    return typeof data === "string" ? new TextEncoder().encode(data) : data;
  }

  function dosDateTime(ms) {
    const d = new Date(ms);
    const year = Math.max(1980, d.getUTCFullYear());
    return {
      date: ((year - 1980) << 9) | ((d.getUTCMonth() + 1) << 5) | d.getUTCDate(),
      time: (d.getUTCHours() << 11) | (d.getUTCMinutes() << 5) | Math.floor(d.getUTCSeconds() / 2),
    };
  }

  function localHeader(nameBytes, entry, when) {
    const header = new Uint8Array(LOCAL_HEADER_SIZE + nameBytes.length);
    const view = new DataView(header.buffer);
    view.setUint32(0, LOCAL_SIGNATURE, true);
    view.setUint16(4, VERSION_NEEDED, true);
    view.setUint16(6, UTF8_FLAG, true);
    view.setUint16(8, 0, true);
    view.setUint16(10, when.time, true);
    view.setUint16(12, when.date, true);
    view.setUint32(14, entry.crc, true);
    view.setUint32(18, entry.data.length, true);
    view.setUint32(22, entry.data.length, true);
    view.setUint16(26, nameBytes.length, true);
    view.setUint16(28, 0, true);
    header.set(nameBytes, LOCAL_HEADER_SIZE);
    return header;
  }

  function centralHeader(nameBytes, entry, when) {
    const header = new Uint8Array(CENTRAL_HEADER_SIZE + nameBytes.length);
    const view = new DataView(header.buffer);
    view.setUint32(0, CENTRAL_SIGNATURE, true);
    view.setUint16(4, VERSION_MADE_BY, true);
    view.setUint16(6, VERSION_NEEDED, true);
    view.setUint16(8, UTF8_FLAG, true);
    view.setUint16(10, 0, true);
    view.setUint16(12, when.time, true);
    view.setUint16(14, when.date, true);
    view.setUint32(16, entry.crc, true);
    view.setUint32(20, entry.data.length, true);
    view.setUint32(24, entry.data.length, true);
    view.setUint16(28, nameBytes.length, true);
    view.setUint32(38, UNIX_REGULAR_FILE, true);
    view.setUint32(42, entry.offset, true);
    header.set(nameBytes, CENTRAL_HEADER_SIZE);
    return header;
  }

  function checkEntries(files) {
    if (files.length > MAX_ENTRIES) throw new Error("too many files for a ZIP archive");
    for (const file of files) {
      if (typeof file.name !== "string" || file.name === "" || file.name.startsWith("/") || file.name.split("/").includes("..")) {
        throw new Error("unsafe ZIP entry name: " + file.name);
      }
      if (toBytes(file.data).length > MAX_SIZE) throw new Error("file too large for a ZIP archive: " + file.name);
    }
  }

  /** files: [{name, data: string | Uint8Array}] -> Uint8Array of a ZIP archive. */
  function createZip(files, modifiedMs) {
    checkEntries(files);
    const when = dosDateTime(modifiedMs === undefined ? Date.now() : modifiedMs);
    const parts = [];
    const central = [];
    let offset = 0;
    for (const file of files) {
      const nameBytes = new TextEncoder().encode(file.name);
      const data = toBytes(file.data);
      const entry = { data, crc: crc32(data), offset };
      const local = localHeader(nameBytes, entry, when);
      parts.push(local, data);
      central.push(centralHeader(nameBytes, entry, when));
      offset += local.length + data.length;
    }
    const centralSize = central.reduce((sum, c) => sum + c.length, 0);
    const end = new Uint8Array(END_RECORD_SIZE);
    const view = new DataView(end.buffer);
    view.setUint32(0, END_SIGNATURE, true);
    view.setUint16(8, files.length, true);
    view.setUint16(10, files.length, true);
    view.setUint32(12, centralSize, true);
    view.setUint32(16, offset, true);
    const all = [...parts, ...central, end];
    const out = new Uint8Array(all.reduce((sum, p) => sum + p.length, 0));
    let at = 0;
    for (const part of all) {
      out.set(part, at);
      at += part.length;
    }
    return out;
  }

  function subtle() {
    if (root.crypto && root.crypto.subtle) return root.crypto.subtle;
    if (isNode) return require("node:crypto").webcrypto.subtle;
    throw new Error("SubtleCrypto is not available");
  }

  async function sha256Hex(data) {
    const digest = await subtle().digest("SHA-256", toBytes(data));
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
  }

  const api = { crc32, createZip, sha256Hex, toBytes };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).zip = api;
  }
})(globalThis);
