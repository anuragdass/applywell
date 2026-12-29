(words) => {
  let notice = null;
  const gone = new Promise((resolve) => {
    const observer = new MutationObserver((changes) => {
      for (const { addedNodes } of changes) {
        notice = [...addedNodes].find((node) => node.textContent.includes(words)) ?? notice;
      }
      if (notice && !notice.isConnected) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
  });
  return { gone };
}
