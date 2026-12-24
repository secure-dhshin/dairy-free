const CATEGORY_LABELS = {
  'Milk alternative': '유제품 대체',
  'Meal': '식사·간편식',
  'Dessert': '디저트',
  'Sauce / condiment': '소스·조미료',
};

const STATUS_LABELS = {
  'Posted': '게시됨',
  'Ready': '게시 대기',
  'Needs review': '검토 중',
};

const state = {
  products: [],
  activeCategory: 'ALL',
  search: '',
  onlyRetailer: false,
  onlyVerifiedCrossContact: false,
};

const el = (id) => document.getElementById(id);

function formatDate(iso) {
  if (!iso) return '-';
  return iso.replace('T', ' ').replace('Z', ' UTC');
}

function escapeHtml(str) {
  return String(str || '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function renderCategories() {
  const container = el('category-filters');
  const counts = {};
  for (const p of state.products) {
    if (!p.category) continue;
    counts[p.category] = (counts[p.category] || 0) + 1;
  }

  const keys = ['ALL', ...Object.keys(counts)];
  container.innerHTML = keys
    .map((key) => {
      const label = key === 'ALL'
        ? `전체 (${state.products.length})`
        : `${CATEGORY_LABELS[key] || key} (${counts[key]})`;
      const active = state.activeCategory === key ? 'active' : '';
      return `<button type="button" class="cat-btn ${active}" data-cat="${escapeHtml(key)}">${escapeHtml(label)}</button>`;
    })
    .join('');

  container.querySelectorAll('.cat-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.activeCategory = btn.dataset.cat;
      renderCategories();
      renderProducts();
    });
  });
}

function filteredProducts() {
  const q = state.search.trim().toLowerCase();
  return state.products.filter((p) => {
    if (state.activeCategory !== 'ALL' && p.category !== state.activeCategory) return false;
    if (state.onlyRetailer && !p.has_retailer_link) return false;
    if (state.onlyVerifiedCrossContact && p.cross_contact_unconfirmed) return false;
    if (!q) return true;
    const haystack = [
      p.editorial_title,
      p.name_display,
      p.name_en,
      p.brand,
      p.category,
      CATEGORY_LABELS[p.category] || '',
      ...(p.tags || []),
      ...(p.ingredients_kr || []),
      ...(p.ingredients_en || []),
    ]
      .join(' ')
      .toLowerCase();
    return haystack.includes(q);
  });
}

function renderProducts() {
  const items = filteredProducts();
  el('result-count').textContent = `${items.length}개 제품`;
  const grid = el('product-grid');
  const empty = el('empty-state');

  if (!items.length) {
    grid.innerHTML = '';
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  grid.innerHTML = items
    .map((p) => {
      const catLabel = CATEGORY_LABELS[p.category] || p.category;
      const statusLabel = STATUS_LABELS[p.queue_status] || p.queue_status;
      const imgHtml = p.image_url
        ? `<img src="${escapeHtml(p.image_url)}" alt="${escapeHtml(p.name_display)}" loading="lazy">`
        : `<span class="card-img-placeholder">이미지 준비 중</span>`;
      const ccBadge = p.cross_contact_unconfirmed
        ? `<span class="badge badge-warn">교차접촉 확인 필요</span>`
        : '';

      return `
        <article class="card" tabindex="0" role="button" data-id="${escapeHtml(p.id)}" aria-label="${escapeHtml(p.editorial_title || p.name_display)} 상세 보기">
          <div class="card-img-wrap">${imgHtml}</div>
          <div class="card-body">
            <div class="card-top">
              <span class="badge">${escapeHtml(catLabel)}</span>
              <span class="badge badge-status">${escapeHtml(statusLabel)}</span>
            </div>
            <h2 class="card-title">${escapeHtml(p.editorial_title || p.name_display)}</h2>
            <p class="card-sub">${escapeHtml(p.brand)} · ${escapeHtml(p.net_weight || '용량 미기재')}</p>
            <div>${ccBadge}</div>
            <div class="card-meta">
              <span>${escapeHtml(p.country_seller || '-')}</span>
              <span>검증: ${escapeHtml(p.verified_on || '-')}</span>
            </div>
          </div>
        </article>
      `;
    })
    .join('');

  grid.querySelectorAll('.card').forEach((card) => {
    const open = () => openModal(card.dataset.id);
    card.addEventListener('click', open);
    card.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        open();
      }
    });
  });
}

function fillList(elementId, list, fallback) {
  const target = el(elementId);
  if (!list || !list.length) {
    target.innerHTML = `<li>${escapeHtml(fallback)}</li>`;
    return;
  }
  target.innerHTML = list.map((item) => `<li>${escapeHtml(item)}</li>`).join('');
}

function openModal(productId) {
  const p = state.products.find((item) => item.id === productId);
  if (!p) return;

  el('modal-category').textContent = CATEGORY_LABELS[p.category] || p.category;
  el('modal-status').textContent = STATUS_LABELS[p.queue_status] || p.queue_status;
  el('modal-title').textContent = p.editorial_title || p.name_display;
  el('modal-subtitle').textContent = `${p.brand} · ${p.country_seller}`;

  const galleryImages = [...new Set([
    ...(p.image_url ? [p.image_url] : []),
    ...(p.product_image_urls || []),
    ...(p.usage_image_urls || []),
  ])];
  el('modal-gallery').innerHTML = galleryImages
    .map((url) => `<img src="${escapeHtml(url)}" alt="${escapeHtml(p.name_display)}" loading="lazy">`)
    .join('');

  const specs = [
    ['용량/규격', p.net_weight || '미기재'],
    ['가격/통화', p.price_currency || '미기재'],
    ['제품 ID', p.id],
    ['검증일', p.verified_on || '-'],
  ];
  el('modal-specs').innerHTML = specs
    .map(([k, v]) => `<span class="spec-pill"><strong>${escapeHtml(k)}:</strong> ${escapeHtml(v)}</span>`)
    .join('');

  fillList('modal-review', p.short_review, '등록된 요약이 없습니다.');
  fillList('modal-allergen', p.allergen_statement, '별도 알레르기 표기 없음');
  fillList('modal-check', p.ingredient_check, '점검 내역 없음');
  fillList('modal-cross', p.cross_contact_warning, '교차접촉 안내 없음 (실물 라벨 확인 필요)');

  el('modal-ing-kr').textContent = (p.ingredients_kr || []).join(', ') || '한국어 원재료 정보 없음';
  el('modal-ing-en').textContent = (p.ingredients_en || []).join(', ') || 'No English ingredients listed';

  const actions = [];
  if (p.retailer_url) {
    actions.push(`<a class="btn-primary" href="${escapeHtml(p.retailer_url)}" target="_blank" rel="noopener noreferrer">구매처 보기</a>`);
  }
  if (p.product_url) {
    actions.push(`<a class="${p.retailer_url ? 'btn-secondary' : 'btn-primary'}" href="${escapeHtml(p.product_url)}" target="_blank" rel="noopener noreferrer">공식 제품 페이지</a>`);
  }
  if (p.verification_source_url && p.verification_source_url !== p.product_url) {
    actions.push(`<a class="btn-secondary" href="${escapeHtml(p.verification_source_url)}" target="_blank" rel="noopener noreferrer">검증 출처</a>`);
  }
  el('modal-actions').innerHTML = actions.join('');
  el('modal-verified').textContent = `검증 기준일: ${p.verified_on || '-'} · 태그: ${(p.tags || []).join(', ') || '-'}`;

  el('product-dialog').showModal();
}

async function init() {
  try {
    const res = await fetch('./data/products.json', { cache: 'no-cache' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.products = data.products || [];
    el('sync-meta').textContent = `동기화: ${formatDate(data.generated_at)} · ${data.published_count}건`;
    el('footer-status').textContent =
      `시트 전체 ${data.total_rows_in_sheet}행 중 노출 필터 [${(data.published_status_filter || []).join(', ')}] 적용 · ` +
      `상태 분포: ${Object.entries(data.status_counts || {}).map(([k, v]) => `${k} ${v}`).join(', ')}`;
    renderCategories();
    renderProducts();
  } catch (err) {
    el('sync-meta').textContent = '데이터 로드 실패';
    el('empty-state').hidden = false;
    el('empty-state').textContent = `products.json을 불러오지 못했습니다 (${err.message}).`;
  }
}

el('search-input').addEventListener('input', (e) => {
  state.search = e.target.value;
  renderProducts();
});
el('filter-retailer').addEventListener('change', (e) => {
  state.onlyRetailer = e.target.checked;
  renderProducts();
});
el('filter-verified-cc').addEventListener('change', (e) => {
  state.onlyVerifiedCrossContact = e.target.checked;
  renderProducts();
});
el('modal-close').addEventListener('click', () => el('product-dialog').close());
el('product-dialog').addEventListener('click', (e) => {
  if (e.target === el('product-dialog')) el('product-dialog').close();
});

init();
