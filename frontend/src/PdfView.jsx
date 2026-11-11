import { useCallback, useEffect, useRef, useState } from "react";
import * as pdfjsLib from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl;

// Renders every page of a PDF inside its own scroll area. `zoom` 1 = fit to the
// width of the area. In `drawing` mode staff drag rectangles over the page; each
// box is reported in FRACTIONS of the page (x0,y0,x1,y1) so the backend can map
// it onto the PDF regardless of screen size or zoom.
//
// onInfo({ total }) once the pages are known; onPage(n) as the user scrolls.
export default function PdfView({ url, zoom = 1, drawing = false, boxes = [], onAddBox, onInfo, onPage }) {
  const [pages, setPages] = useState([]);
  const [error, setError] = useState("");
  const scrollRef = useRef(null);

  useEffect(() => {
    let cancelled = false;
    let doc = null;
    setPages([]);
    setError("");
    pdfjsLib
      .getDocument({ url, withCredentials: true })
      .promise.then(async (d) => {
        doc = d;
        const out = [];
        for (let i = 1; i <= d.numPages; i++) out.push(await d.getPage(i));
        if (!cancelled) {
          setPages(out);
          onInfo?.({ total: out.length });
          onPage?.(1);
        }
      })
      .catch((e) => !cancelled && setError(e?.message || "Could not load the PDF"));
    return () => {
      cancelled = true;
      doc?.destroy();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url]);

  // Which page is at the top of the view? Reported for the "1 / 3" pill.
  const onScroll = useCallback(() => {
    const box = scrollRef.current;
    if (!box) return;
    const probe = box.scrollTop + box.clientHeight / 3;
    let current = 1;
    // .pdf-scroll is position:relative, so offsetTop is measured inside it.
    box.querySelectorAll(".pdf-page").forEach((el, i) => {
      if (el.offsetTop <= probe) current = i + 1;
    });
    onPage?.(current);
  }, [onPage]);

  if (error) return <div className="pdf-error">{error}</div>;
  if (!pages.length) return <div className="pdf-loading">Loading preview…</div>;
  return (
    <div className="pdf-scroll" ref={scrollRef} onScroll={onScroll}>
      <div className="pdf-pages" style={{ width: `${zoom * 100}%` }}>
        {pages.map((p, i) => (
          <Page
            key={`${url}-${i}`}
            page={p}
            index={i}
            total={pages.length}
            drawing={drawing}
            boxes={boxes.filter((b) => b.page === i)}
            onAddBox={onAddBox}
          />
        ))}
      </div>
    </div>
  );
}

function Page({ page, index, total, drawing, boxes, onAddBox }) {
  const canvasRef = useRef(null);
  const wrapRef = useRef(null);
  const taskRef = useRef(null);
  const lastWidth = useRef(0);
  const generation = useRef(0);
  const [drag, setDrag] = useState(null);

  // (Re)draw the page at the width it currently has on screen — runs again when
  // the zoom, the window size or fullscreen changes that width.
  const draw = useCallback(async () => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return;
    const width = wrap.clientWidth;
    if (!width || Math.abs(width - lastWidth.current) < 2) return;
    lastWidth.current = width;
    const mine = ++generation.current;
    if (taskRef.current) {
      taskRef.current.cancel();
      try {
        await taskRef.current.promise;
      } catch {
        /* cancelled — expected */
      }
    }
    if (mine !== generation.current) return;
    const base = page.getViewport({ scale: 1 });
    const ratio = window.devicePixelRatio || 1;
    const vp = page.getViewport({ scale: (width / base.width) * ratio });
    canvas.width = vp.width;
    canvas.height = vp.height;
    const task = page.render({ canvas, canvasContext: canvas.getContext("2d"), viewport: vp });
    taskRef.current = task;
    try {
      await task.promise;
    } catch (e) {
      if (e?.name !== "RenderingCancelledException") console.error(e);
    }
  }, [page]);

  useEffect(() => {
    const ro = new ResizeObserver(() => draw());
    ro.observe(wrapRef.current);
    draw();
    return () => {
      ro.disconnect();
      generation.current++;
      lastWidth.current = 0;
      taskRef.current?.cancel();
    };
  }, [draw]);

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
      {total > 1 && <div className="pdf-page-no">Page {index + 1} of {total}</div>}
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
