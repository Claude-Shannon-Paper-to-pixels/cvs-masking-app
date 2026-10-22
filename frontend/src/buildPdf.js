import { PDFDocument } from "pdf-lib";

// Decode a Blob/File into something drawable on a canvas, with EXIF orientation
// already applied. `createImageBitmap(..., { imageOrientation: "from-image" })`
// rotates the pixels deterministically across browsers (and decodes off the main
// thread); the `<img>` fallback covers engines without that option (older Safari),
// where modern WebKit still honours EXIF for `<img>` draws.
export async function decodeImage(blob) {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(blob, {
        imageOrientation: "from-image",
      });
      return { source: bitmap, width: bitmap.width, height: bitmap.height };
    } catch {
      // Fall through to the <img> path (e.g. unsupported option).
    }
  }
  return loadImageElement(blob);
}

function loadImageElement(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve({ source: img, width: img.naturalWidth, height: img.naturalHeight });
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("Could not read image"));
    };
    img.src = url;
  });
}

// Downscale + JPEG-encode a captured photo on a canvas. Capping the longest
// edge keeps the PDF small over mobile networks; optional grayscale helps the
// downstream RapidOCR pipeline and shrinks the file further.
async function toJpegBytes(blob, { maxEdge = 2000, quality = 0.82, grayscale = false }) {
  const { source, width: srcW, height: srcH } = await decodeImage(blob);
  const scale = Math.min(1, maxEdge / Math.max(srcW, srcH));
  const width = Math.max(1, Math.round(srcW * scale));
  const height = Math.max(1, Math.round(srcH * scale));

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.drawImage(source, 0, 0, width, height);
  if (typeof source.close === "function") source.close(); // free the ImageBitmap

  if (grayscale) {
    const data = ctx.getImageData(0, 0, width, height);
    const px = data.data;
    for (let i = 0; i < px.length; i += 4) {
      const g = (px[i] * 0.299 + px[i + 1] * 0.587 + px[i + 2] * 0.114) | 0;
      px[i] = px[i + 1] = px[i + 2] = g;
    }
    ctx.putImageData(data, 0, 0);
  }

  const jpegBlob = await new Promise((resolve) =>
    canvas.toBlob(resolve, "image/jpeg", quality),
  );

  // Release the canvas backing store immediately. iOS Safari keeps decoded
  // canvas memory live and enforces a hard per-session canvas-area budget;
  // without this, encoding many full-resolution photos in one go (a 7–8 page
  // scan) accumulates until toBlob starts returning null and the build fails.
  // Zeroing the dimensions frees that memory between pages.
  canvas.width = 0;
  canvas.height = 0;

  if (!jpegBlob) {
    // toBlob yields null when the browser can't encode the page — almost always
    // memory pressure on a phone after several large pages. Fail with a clear,
    // actionable message instead of an opaque "null.arrayBuffer()" TypeError.
    throw new Error(
      "Couldn't process a scanned page — the device ran low on memory. " +
        "Upload fewer pages at a time (e.g. split into two uploads) and retry.",
    );
  }

  const bytes = new Uint8Array(await jpegBlob.arrayBuffer());
  return { bytes, width, height };
}

// Combine captured page images (in order) into a single PDF File, one image
// per page. Returns a File ready to POST to the upload endpoint. `onProgress`,
// if given, is called as `(done, total)` after each page is encoded so the UI
// can show "Preparing page N/M…".
export async function buildPdfFromImages(
  blobs,
  { fileName, grayscale = false, onProgress } = {},
) {
  const pdf = await PDFDocument.create();
  const total = blobs.length;
  let done = 0;
  for (const blob of blobs) {
    const { bytes, width, height } = await toJpegBytes(blob, { grayscale });
    const jpg = await pdf.embedJpg(bytes);
    const page = pdf.addPage([width, height]);
    page.drawImage(jpg, { x: 0, y: 0, width, height });
    done += 1;
    onProgress?.(done, total);
  }
  const pdfBytes = await pdf.save();
  const name = fileName || "mobile-scan.pdf";
  return new File([pdfBytes], name, { type: "application/pdf" });
}
