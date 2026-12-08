// Restaurant-style wine list HTML, shared by the printed menu and the /guest page.
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function groupBy(list, fn) {
  const g = {};
  for (const w of list) (g[fn(w)] ||= []).push(w);
  return g;
}

const STYLE_ORDER = ['Sparkling', 'White', 'Orange', 'Rosé', 'Red', 'Dessert', 'Fortified'];
const STYLE_TITLE = { Sparkling: 'Champagne & Sparkling', White: 'White', Orange: 'Orange', 'Rosé': 'Rosé', Red: 'Red', Dessert: 'Sweet Wines', Fortified: 'Port & Fortified' };
const cleanPrice = p => String(p ?? '').replace(/\(?\s*est\.?\s*\)?/gi, '').trim();

// list: wines ({name, vintage, info}); on: {producer, region, grapes, notes, food, decant, score, peak, price}
function menuHtml(list, on, title, subtitle) {
  const sections = Object.entries(groupBy(list, w => w.info.style))
    .sort((a, b) => STYLE_ORDER.indexOf(a[0]) - STYLE_ORDER.indexOf(b[0]))
    .map(([style, ws]) => {
      const countries = Object.entries(groupBy(ws, w => w.info.country)).sort((a, b) => a[0].localeCompare(b[0]));
      return `<section><h2>${esc(STYLE_TITLE[style] || style)}</h2>${countries.map(([country, cws]) =>
        `<h3>${esc(country)}</h3>${cws.sort((a, b) => a.info.region.localeCompare(b.info.region) || a.name.localeCompare(b.name)).map(w => {
          const i = w.info;
          const meta = [on.producer && i.producer, on.region && i.region, on.grapes && i.grapes].filter(Boolean).join(' · ');
          const notes = [on.notes && i.tasting_notes, on.food && `Pairs with ${i.food_pairing.replace(/^./, c => c.toLowerCase())}`,
                         on.decant && i.decant, on.score && i.critic_score, on.peak && i.peak && `At its best: ${i.peak}`].filter(Boolean);
          return `<div class="entry"><div class="main">
              <div><span class="name">${esc(w.name)}</span><span class="vint">${esc(w.vintage)}</span></div>
              ${meta ? `<div class="meta">${esc(meta)}</div>` : ''}
              ${notes.map(n => `<div class="note">${esc(n)}</div>`).join('')}
            </div>${on.price ? `<span class="lead"></span><span class="price">${esc(cleanPrice(i.price_estimate))}</span>` : ''}</div>`;
        }).join('')}`).join('')}</section>`;
    }).join('');
  return `<div class="menu">
    <div class="masthead"><div class="orn">❦</div><h1>${esc(title)}</h1>
      ${subtitle ? `<p>${esc(subtitle)}</p>` : ''}</div>
    <hr class="rule">${sections}
    <footer>Vintages are subject to availability. Please ask your sommelier for guidance.</footer></div>`;
}
