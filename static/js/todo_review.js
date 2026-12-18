// A folded league card can hide a time-sensitive decision. Link to the earliest one.
document.addEventListener("DOMContentLoaded", function () {
  const links = Array.from(document.querySelectorAll("#todo-dashboard [data-review-due]"));
  if (!links.length) return;
  const due = (link) => Number(link.dataset.reviewDue || Infinity);
  const first = links.sort((a, b) => due(a) - due(b))[0];
  const message = links.length === 1 ? "Before kickoff" : links.length + " reviews before kickoff";
  const toast = window.rcj.toast(message, { level: "warning", timeout: 10000 });
  const action = document.createElement("a");
  action.href = first.href;
  action.textContent = first.textContent;
  toast.append(" · ", action);
});
