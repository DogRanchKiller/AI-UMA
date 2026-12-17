const step = document.querySelector('.steps select');
const next = document.getElementById('next');
const panels = document.querySelectorAll('article');
function show() {
  panels.forEach((panel, i) => { panel.hidden = i !== step.selectedIndex; });
  next.textContent = step.selectedIndex === panels.length - 1 ? '从头回放' : '下一步';
}
step.addEventListener('change', show);
next.addEventListener('click', () => {
  step.selectedIndex = (step.selectedIndex + 1) % panels.length;
  show();
});
show();
