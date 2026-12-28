() => {
  const form = document.getElementById("application-form");
  if (!form) return [];

  const words = (node) => (node?.innerText ?? "").replace(/\s+/g, " ").replace(/\s*\*$/, "").trim();
  const isRequired = (node) =>
    !node?.disabled && (node?.required || node?.getAttribute("aria-required") === "true");
  const fields = new Map();

  const isRefused = (node) => node?.getAttribute("aria-invalid") === "true";

  const add = (id, label, required, filled, refused) => {
    if (!id) return;
    const known = fields.get(id);
    fields.set(id, {
      id,
      label: known?.label || label,
      required: Boolean(known?.required || required),
      filled: Boolean(known?.filled || filled),
      refused: Boolean(known?.refused || refused),
    });
  };

  const addUpload = (upload) => {
    const title = document.getElementById(upload.getAttribute("aria-labelledby"));
    add(
      title.id.replace("upload-label-", ""),
      words(title),
      isRequired(upload),
      upload.querySelector(".file-upload__filename") || upload.querySelector("textarea")?.value,
      isRefused(upload) || upload.querySelector("[aria-invalid=true]"),
    );
  };

  const addBox = (box) => {
    const group = box.closest("fieldset");
    const title = group?.querySelector("legend") ?? box.labels[0];
    add(box.name, words(title), isRequired(box) || isRequired(group), box.checked, isRefused(box));
  };

  const addField = (field) => {
    const menu = field.closest(".select__control");
    // What was typed to search a list is no answer.
    const filled = menu
      ? menu.querySelector(".select__single-value, .select__multi-value")
      : field.value;
    const label = words(field.labels[0]) || field.getAttribute("aria-label") || "";
    add(field.id, label, isRequired(field), filled, isRefused(field));
  };

  const ours = "input:not([type=search], [type=hidden], [aria-hidden=true]), textarea, .file-upload";
  for (const node of form.querySelectorAll(ours)) {
    if (node.matches(".file-upload")) addUpload(node);
    else if (node.closest(".file-upload")) continue;
    else if (node.matches("[type=checkbox], [type=radio]")) addBox(node);
    else addField(node);
  }
  return [...fields.values()];
}
