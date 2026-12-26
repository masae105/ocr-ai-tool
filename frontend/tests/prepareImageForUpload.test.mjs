import assert from "node:assert/strict";
import { File } from "node:buffer";
import { readFileSync } from "node:fs";
import test from "node:test";
import typescript from "typescript";

const source = readFileSync(
  new URL("../src/prepareImageForUpload.ts", import.meta.url),
  "utf8",
);
const { outputText } = typescript.transpileModule(source, {
  compilerOptions: { module: typescript.ModuleKind.ES2020 },
});
const { prepareImageForUpload } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`
);

function replaceGlobal(t, name, value) {
  const original = Object.getOwnPropertyDescriptor(globalThis, name);
  Object.defineProperty(globalThis, name, {
    configurable: true,
    writable: true,
    value,
  });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, name, original);
    else delete globalThis[name];
  });
}

function setup(t, { width = 3200, height = 1600, blobType = "image/jpeg" } = {}) {
  const calls = { closed: 0 };
  const image = { width, height, close: () => { calls.closed += 1; } };
  const context = {
    fillRect: (...args) => { calls.fill = args; },
    drawImage: (...args) => { calls.draw = args; },
  };
  const canvas = {
    width: 0,
    height: 0,
    getContext: () => context,
    toBlob: (callback, type, quality) => {
      calls.encoding = [type, quality];
      callback(blobType === null ? null : new Blob(["jpeg"], { type: blobType }));
    },
  };
  replaceGlobal(t, "File", File);
  replaceGlobal(t, "createImageBitmap", async () => image);
  replaceGlobal(t, "document", { createElement: () => canvas });
  return { calls, canvas };
}

test("PDF は変換せずそのまま返す", async (t) => {
  setup(t);
  globalThis.createImageBitmap = () => assert.fail("PDF をデコードしない");
  const file = new File(["pdf"], "invoice.pdf", { type: "application/pdf" });
  assert.equal(await prepareImageForUpload(file), file);
});

test("長辺1600px以下の JPEG は元のファイルを返す", async (t) => {
  const { calls } = setup(t, { width: 1600, height: 900 });
  const file = new File(["jpeg"], "invoice.jpeg", { type: "image/jpeg" });
  assert.equal(await prepareImageForUpload(file), file);
  assert.equal(calls.closed, 1);
  assert.equal(calls.encoding, undefined);
});

test("大きい JPEG を比率を維持して縮小し JPEG で保存する", async (t) => {
  const { calls, canvas } = setup(t, { width: 3200, height: 2000 });
  const file = new File(["original"], "invoice.jpeg", {
    type: "image/jpeg",
    lastModified: 123,
  });
  const result = await prepareImageForUpload(file);
  assert.notEqual(result, file);
  assert.equal(result.name, "invoice.jpg");
  assert.equal(result.type, "image/jpeg");
  assert.equal(result.lastModified, 123);
  assert.deepEqual([canvas.width, canvas.height], [1600, 1000]);
  assert.deepEqual(calls.fill, [0, 0, 1600, 1000]);
  assert.deepEqual(calls.draw.slice(1), [0, 0, 1600, 1000]);
  assert.deepEqual(calls.encoding, ["image/jpeg", 0.85]);
  assert.equal(calls.closed, 1);
});

test("縦長 PNG と小さい WebP を JPEG に変換する", async (t) => {
  const { calls, canvas } = setup(t, { width: 800, height: 2400 });
  const png = new File(["png"], "invoice.scan.png", { type: "image/png" });
  const result = await prepareImageForUpload(png);
  assert.equal(result.name, "invoice.scan.jpg");
  assert.deepEqual([canvas.width, canvas.height], [533, 1600]);
  assert.deepEqual(calls.encoding, ["image/jpeg", 0.85]);

  globalThis.createImageBitmap = async () => ({
    width: 640,
    height: 480,
    close() {},
  });
  const webp = new File(["webp"], "photo.webp", { type: "image/webp" });
  const webpResult = await prepareImageForUpload(webp);
  assert.equal(webpResult.name, "photo.jpg");
  assert.deepEqual([canvas.width, canvas.height], [640, 480]);
});

test("デコードや JPEG 変換に失敗した場合は元のファイルを返す", async (t) => {
  const { calls } = setup(t, { blobType: null });
  const originalWarn = console.warn;
  const warnings = [];
  console.warn = (...args) => { warnings.push(args); };
  t.after(() => { console.warn = originalWarn; });
  const file = new File(["png"], "invoice.png", { type: "image/png" });
  assert.equal(await prepareImageForUpload(file), file);
  assert.equal(calls.closed, 1);

  globalThis.createImageBitmap = async () => { throw new Error("decode"); };
  assert.equal(await prepareImageForUpload(file), file);
  assert.equal(warnings.length, 2);
});

test("JPEG 以外の形式でエンコードされた場合は元のファイルを返す", async (t) => {
  setup(t, { blobType: "image/png" });
  const originalWarn = console.warn;
  console.warn = () => {};
  t.after(() => { console.warn = originalWarn; });
  const file = new File(["png"], "invoice.png", { type: "image/png" });
  assert.equal(await prepareImageForUpload(file), file);
});
