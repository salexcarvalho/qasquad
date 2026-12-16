"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const zip = require("../src/lib/zip.js");

test("crc32 and sha256 known answers", async () => {
  assert.equal(zip.crc32(new TextEncoder().encode("123456789")), 0xcbf43926);
  assert.equal(await zip.sha256Hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
});

test("createZip writes a readable central directory", () => {
  const bytes = zip.createZip([{ name: "a/x.txt", data: "hello" }, { name: "a/y.bin", data: new Uint8Array([1, 2, 3]) }], Date.UTC(2026, 11, 15));
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const endAt = bytes.length - 22;
  assert.equal(view.getUint32(endAt, true), 0x06054b50);
  assert.equal(view.getUint16(endAt + 10, true), 2);
  assert.equal(view.getUint32(0, true), 0x04034b50);
});

test("createZip refuses unsafe names", () => {
  for (const name of ["../evil", "/abs", "a/../b", ""]) {
    assert.throws(() => zip.createZip([{ name, data: "x" }]), /unsafe ZIP entry name/);
  }
});
