const reader = document.querySelector("[data-reader]");
if (reader) {
  const switcher = reader.querySelector(".reader-switcher");
  const controls = Array.from(switcher.querySelectorAll("[data-reader-show]"));

  function showPane(active) {
    reader.dataset.readerActive = active;
    for (const control of controls) {
      control.setAttribute("aria-pressed", String(control.dataset.readerShow === active));
    }
  }

  for (const control of controls) {
    control.addEventListener("click", () => showPane(control.dataset.readerShow));
  }
  showPane(reader.dataset.readerDefault);
  switcher.hidden = false;

  const preview = reader.querySelector("[data-reader-fetch]");
  if (preview) {
    preview.dataset.fetchState = "waiting";
    preview.querySelector(".reader-fetch-status").hidden = false;
  }
  if (preview && "IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        observer.disconnect();
        loadPdfPreview(preview);
      }
    }, { rootMargin: "160px" });

    observer.observe(preview);
  } else if (preview) {
    loadPdfPreview(preview);
  }
}

async function loadPdfPreview(preview) {
  const limit = 20 * 1024 * 1024;
  const status = preview.querySelector(".reader-fetch-status");
  const frame = preview.querySelector(".reader-pdf");
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 25000);
  preview.dataset.fetchState = "loading";

  try {
    const response = await fetch(preview.dataset.readerFetch, {
      credentials: "omit",
      referrerPolicy: "no-referrer",
      signal: controller.signal,
    });
    if (!response.ok || Number(response.headers.get("content-length")) > limit || !response.body) {
      throw new Error("PDF response unavailable");
    }

    const stream = response.body.getReader();
    const chunks = [];
    let total = 0;
    while (true) {
      const { value, done } = await stream.read();
      if (done) break;
      total += value.byteLength;
      if (total > limit) throw new Error("PDF exceeds the preview limit");
      chunks.push(value);
    }
    const pdf = new Blob(chunks, { type: "application/pdf" });
    if (await pdf.slice(0, 5).text() !== "%PDF-") throw new Error("Document is not a PDF");

    const objectUrl = URL.createObjectURL(pdf);
    window.addEventListener("pagehide", (event) => {
      if (!event.persisted) URL.revokeObjectURL(objectUrl);
    });
    frame.src = objectUrl + "#navpanes=0&view=FitH";
    frame.hidden = false;
    status.hidden = true;
    preview.dataset.fetchState = "ready";
  } catch {
    controller.abort();
    status.textContent = "PDF 暂时无法预览，可使用上方的链接打开。";
    preview.dataset.fetchState = "failed";
  } finally {
    window.clearTimeout(timeout);
  }
}
