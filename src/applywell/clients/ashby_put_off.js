(words) => {
  const says = (node) => node.nodeName !== "SCRIPT" && node.textContent.includes(words);
  let wasShown = false;
  const gone = new Promise((resolve) => {
    const observer = new MutationObserver((changes) => {
      const isShown = document.body.innerText.includes(words);
      wasShown ||= isShown || changes.flatMap(({ addedNodes }) => [...addedNodes]).some(says);
      if (wasShown && !isShown) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(document.body, {
      attributes: true,
      characterData: true,
      childList: true,
      subtree: true,
    });
  });
  return { gone };
}
