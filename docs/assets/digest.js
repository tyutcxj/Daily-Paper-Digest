const dateSelector = document.querySelector("#digest-date");

dateSelector?.addEventListener("change", () => {
  if (dateSelector.value) window.location.assign(dateSelector.value);
});

document.addEventListener("click", (event) => {
  const trigger = event.target.closest("[data-dialog]");
  if (trigger) {
    document.getElementById(trigger.dataset.dialog)?.showModal();
    return;
  }

  if (!(event.target instanceof HTMLDialogElement)) return;
  const dialog = event.target;
  const bounds = dialog.getBoundingClientRect();
  const outside = event.clientX < bounds.left || event.clientX > bounds.right
    || event.clientY < bounds.top || event.clientY > bounds.bottom;
  if (outside) dialog.close();
});
