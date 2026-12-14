const priorities = { warning: 0, reminder: 1 };
const levels = { reminder: '出行提醒', warning: '重要提醒' };

export function visibleAdvice(advice) {
  return advice.items.filter(item => Object.hasOwn(priorities, item.level))
    .sort((a, b) => priorities[a.level] - priorities[b.level]).slice(0, 3);
}

function node(tag, text, css) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (css) element.className = css;
  return element;
}

export function renderAdvice(container, advice) {
  container.replaceChildren();
  if (!advice) return;
  const items = visibleAdvice(advice);
  if (!items.length) {
    container.append(node('p', advice.overall, 'v4-advice-overall'));
    return;
  }
  const cards = node('div', null, 'v4-advice-grid');
  for (const item of items) {
    const card = node('article', null, 'v4-advice-item');
    const heading = node('h4', item.title);
    heading.append(node('span', levels[item.level], 'v4-advice-level v4-advice-' + item.level));
    const details = node('details');
    details.append(node('summary', '数据依据'));
    const evidence = node('ul');
    for (const fact of item.evidence) evidence.append(node('li', fact));
    details.append(evidence);
    card.append(heading, node('p', item.content), details);
    cards.append(card);
  }
  container.append(cards);
}
