() => {
  const form = document.getElementById("form");
  if (!form) return [];

  const titles = ".ashby-application-form-question-title";
  const consents = ".ashby-application-form-texting-consent-description";
  const isFilled = (control) =>
    ["radio", "checkbox"].includes(control.type) ? control.checked : Boolean(control.value);

  const describe = (question) => {
    const title = question.querySelector(titles);
    if (!title || !question.getClientRects().length) return [];
    const controls = [...question.querySelectorAll("input, textarea")].filter(
      (control) => !control.closest(consents),
    );
    const isAnswered =
      controls.some(isFilled) ||
      question.querySelector("[aria-pressed=true], .ashby-application-form-input-file-item");
    return [
      {
        id: question.dataset.fieldPath,
        label: title.textContent.replace(/\s+/g, " ").trim(),
        required: title.matches("[class*='_required_']"),
        filled: Boolean(isAnswered),
        refused: Boolean(question.querySelector("[class*='_validationError_']")),
      },
    ];
  };

  return [...form.querySelectorAll("[data-field-path]")].flatMap(describe);
}
