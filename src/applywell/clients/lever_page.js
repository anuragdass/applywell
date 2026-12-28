() => {
  const form = document.getElementById("application-form");
  if (!form) return [];

  const words = (node) => {
    const mark = node?.querySelector(".required")?.textContent ?? "";
    const text = (node?.textContent ?? "").trim();
    return text.slice(0, text.length - mark.length).replace(/\s+/g, " ").trim();
  };
  const isFilled = (control) =>
    ["radio", "checkbox"].includes(control.type) ? control.checked : Boolean(control.value);

  const describe = (question) => {
    const controls = [...question.querySelectorAll("input:not([type=hidden]), select, textarea")];
    const named = controls.find((control) => control.name);
    if (!named || !question.getClientRects().length) return [];
    const title =
      question.querySelector(".application-label .text") ??
      question.querySelector(".application-label, h4, .application-answer-alternative");
    return [
      {
        id: named.name,
        label: words(title),
        required: Boolean(question.querySelector(".required, [required]")),
        filled: controls.some(isFilled),
        refused: controls.some((control) => !control.checkValidity()),
      },
    ];
  };

  const questions = form.querySelectorAll(
    ".application-question, .section:has(> .application-additional)",
  );
  return [...questions].flatMap(describe);
}
