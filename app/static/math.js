// Typeset maths in an element. Used by the web client and the PDF renderer.
function typeset(element) {
  renderMathInElement(element, {
    delimiters: [
      { left: "$$", right: "$$", display: true },
      { left: "$", right: "$", display: false },
      { left: "\\(", right: "\\)", display: false },
      { left: "\\[", right: "\\]", display: true },
    ],
    // Underscore blanks are invalid LaTeX and would show the whole equation as red source.
    // Full-size fractions are easier to read in print, except inside powers and subscripts.
    preProcess: (math) => math.replace(/(?<![\^_]\{?)\\frac/g, "\\dfrac").replace(/\\text\s*\{\s*(?:\\?_){2,}\s*\}|(?:\\?_){3,}/g, "\\underline{\\hspace{3em}}"),
    trust: false,
    throwOnError: false,
    maxExpand: 200,
    maxSize: 30,
  });
}
if (document.querySelector("meta[http-equiv]") && !document.getElementById("app")) {
  typeset(document.body);
  document.fonts.ready.then(() => { document.body.dataset.ready = "1"; });
}
