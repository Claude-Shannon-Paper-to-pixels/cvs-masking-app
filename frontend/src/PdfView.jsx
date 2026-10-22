import { useEffect, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl;

// Renders every page of a PDF. In `drawing` mode staff drag rectangles over the
// page; each box is reported in FRACTIONS of the page (x0,y0,x1,y1) so the
// backend can map it onto the PDF regardless of screen size.
export default function PdfView({ url, drawing = false, boxes = [], onAddBox }) {
  const [pages, setPages] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    let doc = null;
    pdfjsLib
      .getDocument({ url, withCredentials: true })
      .promise.then(async (d) => {
        doc = d;
        const out = [];
        for (let i = 1; i <= d.numPages; i++) out.push(await d.getPage(i));
        if (!cancelled) {
          setPages(out);
          setError("");
        }
      })
      .catch((e) => !cancelled && setError(e?.message || "Could not load the PDF"));
    return () => {
      cancelled = true;
      doc?.destroy();
    };
  }, [url]);

  if (error) return <div className="pdf-error">{error}</div>;
  if (!pages.length) return <div className="pdf-loading">Loading preview…</div>;
  return (
    <div className="pdf-pages">
      {pages.map((p, i) => (
        <Page
          key={`${url}-${i}`}
          page={p}
          index={i}
          drawing={drawing}
          boxes={boxes.filter((b) => b.page === i)}
          onAddBox={onAddBox}
        />
      ))}
    </div>
  );
}

function Page({ page, index, drawing, boxes, onAddBox }) {
  const canvasRef = useRef(null);
  const wrapRef = useRef(null);
  const [drag, setDrag] = useState(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const width = wrapRef.current?.clientWidth || 700;
    const base = page.getViewport({ scale: 1 });
    const scale = width / base.width;
    const ratio = window.devicePixelRatio || 1;
    const vp = page.getViewport({ scale: scale * ratio });
    canvas.width = vp.width;
    canvas.height = vp.height;
    canvas.style.width = `${vp.width / ratio}px`;
    canvas.style.height = `${vp.height / ratio}px`;
    const task = page.render({ canvas, canvasContext: canvas.getContext("2d"), viewport: vp });
    return () => task.cancel();
  }, [page]);

  const frac = (e) => {
    const r = wrapRef.current.getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
      y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)),
    };
  };

  const down = (e) => {
    if (!drawing) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    const p = frac(e);
    setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y });
  };
  const move = (e) => {
    if (!drag) return;
    const p = frac(e);
    setDrag((d) => ({ ...d, x1: p.x, y1: p.y }));
  };
  const up = () => {
    if (!drag) return;
    const b = {
      page: index,
      x0: Math.min(drag.x0, drag.x1),
      y0: Math.min(drag.y0, drag.y1),
      x1: Math.max(drag.x0, drag.x1),
      y1: Math.max(drag.y0, drag.y1),
    };
    setDrag(null);
    if (b.x1 - b.x0 > 0.005 && b.y1 - b.y0 > 0.005) onAddBox?.(b);
  };

  const rect = (b, cls, key) => (
    <div
      key={key}
      className={cls}
      style={{
        left: `${Math.min(b.x0, b.x1) * 100}%`,
        top: `${Math.min(b.y0, b.y1) * 100}%`,
        width: `${Math.abs(b.x1 - b.x0) * 100}%`,
        height: `${Math.abs(b.y1 - b.y0) * 100}%`,
      }}
    />
  );

  return (
    <div className="pdf-page">
      <div className="pdf-page-no">Page {index + 1}</div>
      <div
        ref={wrapRef}
        className={`pdf-canvas-wrap${drawing ? " drawing" : ""}`}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={() => setDrag(null)}
      >
        <canvas ref={canvasRef} />
        {boxes.map((b, i) => rect(b, "box pending", i))}
        {drag && rect(drag, "box dragging", "drag")}
      </div>
    </div>
  );
}
