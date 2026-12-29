"use strict";
(() => {
    const content = document.getElementById("content");
    let source, documentZip, imageURL, generation = 0, naturalWidth = 0;
    let settings = { zoom: 1, revisions: true, comments: true, imageActionLabel: "Enlarge image" };
    const report = value => window.webkit?.messageHandlers.preview?.postMessage(value);
    const bytes = base64 => Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    const xml = text => {
        const doc = new DOMParser().parseFromString(text, "application/xml");
        if (doc.querySelector("parsererror") || /<!DOCTYPE|<!ENTITY/i.test(text))
            throw new Error("Invalid document XML");
        return doc;
    };
    function fit() {
        if (!naturalWidth) return;
        const scale = Math.min(1, Math.max(1, innerWidth - 32) / naturalWidth) * settings.zoom;
        const element = source.kind === "image" ? content.querySelector("img") : content.querySelector(".docx-wrapper");
        if (element) element.style.zoom = scale;
    }
    function labelImage(image) {
        image.setAttribute("aria-label", [settings.imageActionLabel, image.alt].filter(Boolean).join(" · "));
        image.title = settings.imageActionLabel;
    }
    function bindImages(root, file) {
        root.querySelectorAll("img").forEach((image, index) => {
            image.tabIndex = 0;
            image.setAttribute("role", "button");
            labelImage(image);
            function act(event, type) {
                event.preventDefault();
                event.stopPropagation();
                if (file !== source) return;
                const value = { type, id: file.id };
                if (type === "imageMenu") {
                    value.x = event.clientX;
                    value.y = event.clientY;
                }
                if (file.kind === "docx") {
                    // docx-preview renders retained media as data URLs (useBase64URL).
                    const src = image.getAttribute("src") || "";
                    const comma = src.indexOf(",");
                    if (comma < 0 || !/^data:[^,]*;base64$/i.test(src.slice(0, comma))) return;
                    value.base64 = src.slice(comma + 1);
                    value.number = index + 1;
                }
                report(value);
            }
            image.addEventListener("click", event => {
                if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) act(event, "openImage");
            });
            image.addEventListener("contextmenu", event => act(event, "imageMenu"));
            image.addEventListener("keydown", event => {
                if (!event.repeat && (event.key === " " || event.key === "Enter")) act(event, "openImage");
            });
        });
    }
    async function prepareDocx(data, file) {
        const zip = await JSZip.loadAsync(data);
        const entries = Object.values(zip.files);
        if (entries.length > 10000) throw new Error("Document is too large");
        let expanded = 0;
        for (const entry of entries) {
            expanded += entry._data?.uncompressedSize || 0;
            if (expanded > 128 * 1024 * 1024 || (entry._data?.uncompressedSize || 0) > 32 * 1024 * 1024)
                throw new Error("Document is too large");
            if (entry.name.endsWith(".rels")) {
                const doc = xml(await entry.async("string"));
                for (const rel of Array.from(doc.documentElement.children)) {
                    if (rel.getAttribute("TargetMode") === "External" && !rel.getAttribute("Type")?.endsWith("/hyperlink"))
                        rel.remove();
                }
                zip.file(entry.name, new XMLSerializer().serializeToString(doc));
            }
        }
        const documentPart = zip.file("word/document.xml");
        if (!documentPart) throw new Error("Invalid Word document");
        const doc = xml(await documentPart.async("string"));
        const hasRevisions = doc.getElementsByTagNameNS("*", "ins").length + doc.getElementsByTagNameNS("*", "del").length > 0;
        report({ type: "features", id: file.id, revisions: hasRevisions, comments: !!zip.file("word/comments.xml") });
        return zip.generateAsync({ type: "uint8array", compression: "STORE" });
    }
    async function renderDocx(token) {
        const staged = document.createElement("div");
        await docx.renderAsync(documentZip, staged, staged, {
            renderChanges: settings.revisions, renderComments: settings.comments,
            renderAltChunks: false, ignoreLastRenderedPageBreak: false,
            renderHeaders: true, renderFooters: true, renderFootnotes: true, renderEndnotes: true,
            useBase64URL: true
        });
        if (token !== generation) return;
        const position = { x: scrollX, y: scrollY };
        bindImages(staged, source);
        content.replaceChildren(...staged.childNodes);
        naturalWidth = Math.max(1, ...Array.from(content.querySelectorAll("section.docx"), x => x.offsetWidth));
        fit();
        scrollTo(position.x, position.y);
        report({ type: "rendered", id: source.id, kind: "docx", pages: content.querySelectorAll("section.docx").length });
    }
    window.PCRPreview = {
        async load(value) {
            source = value;
            documentZip = undefined;
            naturalWidth = 0;
            if (imageURL) { URL.revokeObjectURL(imageURL); imageURL = undefined; }
            const token = ++generation;
            try {
                const data = bytes(value.base64);
                if (value.kind === "docx") {
                    const prepared = await prepareDocx(data, value);
                    if (token !== generation) return;
                    documentZip = prepared;
                    await renderDocx(token);
                } else {
                    imageURL = URL.createObjectURL(new Blob([data], { type: value.mime }));
                    const img = document.createElement("img");
                    img.className = "image-preview";
                    img.alt = value.name;
                    img.src = imageURL;
                    await img.decode();
                    if (token !== generation) return;
                    naturalWidth = img.naturalWidth;
                    content.replaceChildren(img);
                    bindImages(content, value);
                    fit();
                    report({ type: "rendered", id: value.id, kind: "image", width: img.naturalWidth, height: img.naturalHeight });
                }
            } catch (error) {
                if (token === generation) report({ type: "error", id: value.id, reason: String(error.message || error) });
            }
        },
        async configure(value) {
            const rerender = documentZip && (value.revisions !== settings.revisions || value.comments !== settings.comments);
            const relabel = value.imageActionLabel && value.imageActionLabel !== settings.imageActionLabel;
            settings = { ...settings, ...value };
            if (relabel) content.querySelectorAll("img").forEach(labelImage);
            if (rerender) await renderDocx(++generation);
            else fit();
        },
        inspection() {
            return {
                highlights: Array.from(content.querySelectorAll("span")).filter(x => getComputedStyle(x).backgroundColor === "rgb(255, 255, 0)").map(x => x.textContent),
                tables: content.querySelectorAll("table").length,
                images: Array.from(content.querySelectorAll("img")).map(x => ({ width: x.naturalWidth, height: x.naturalHeight })),
                insertions: content.querySelectorAll("ins").length, deletions: content.querySelectorAll("del").length,
                text: content.textContent
            };
        }
    };
    addEventListener("resize", fit);
    report({ type: "ready" });
})();
