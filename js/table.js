/**
 * Módulo de Renderização da Tabela de Resultados — Área de Nutrição (PPGN/UFMA).
 * Exibe JIF + Percentil, CiteScore + Percentil, o critério vencedor aplicado e o Estrato CAPES.
 */

import dom from './dom.js';
import appState from './state.js';
import { getFilteredItems, isTechnicalError, isProvisionalResult, getItemMetrics } from './state.js';
import { escapeHTML } from './utils.js';
import { updateAnalytics } from './charts.js?v=20261228-ppgn5';

let lattesCandidatesModal = null;

function fmtPct(val) {
  if (typeof val !== 'number') return null;
  return `${val.toFixed(1).replace('.', ',')}%`;
}

function fmtNum(val, decimals = 1) {
  if (typeof val !== 'number') return null;
  return val.toFixed(decimals);
}

function formatRelevanceTooltip(item) {
  if (isTechnicalError(item)) return 'Consulta não concluída por falha técnica';
  if (item.data_status === 'invalid') return 'ISSN inválido: corrija a entrada e tente novamente';
  if (isProvisionalResult(item)) return 'Resultado pendente: API Elsevier indisponível ou não configurada';
  const estrato = item.classification?.estrato || 'NC';
  const { jif, jifPct, cs, csPct, maxPct } = getItemMetrics(item);
  const parts = [`Estrato ${estrato}`];
  if (maxPct !== null) parts.push(`Maior percentil ${fmtPct(maxPct)}`);
  if (jif !== null) parts.push(`JIF ${fmtNum(jif, 1)}${jifPct !== null ? ` (${fmtPct(jifPct)})` : ''}`);
  if (cs !== null) parts.push(`CiteScore ${fmtNum(cs, 1)}${csPct !== null ? ` (${fmtPct(csPct)})` : ''}`);
  return `Relevância: ${parts.join(' · ')}`;
}

function formatClassificationTooltip(item, displayStatus) {
  const messages = [item.classification?.justification || 'Critério não informado.'];
  if (isTechnicalError(item)) {
    messages.push('Tente novamente em alguns instantes.');
  } else if (item.data_status === 'invalid') {
    messages.push('Informe um ISSN válido no formato XXXX-XXXX.');
  } else if (isProvisionalResult(item)) {
    messages.push('Resultado não incluído nos indicadores; verifique a chave ELSEVIER_API_KEY.');
  }
  if (item.data_status === 'partial' && !isProvisionalResult(item)) {
    messages.push('Classificação calculada com os dados disponíveis localmente.');
  }
  return messages.join(' ');
}

/**
 * Monta o resumo visual explícito de qual métrica e faixa definiram o estrato.
 */
function buildAppliedRuleHTML(item, displayStatus) {
  if (isTechnicalError(item)) {
    return `<div class="rule-applied-cell"><span class="rule-main error-text">Falha na consulta</span><span class="rule-sub">${escapeHTML(item.classification?.justification || '')}</span></div>`;
  }
  if (item.data_status === 'invalid') {
    return `<div class="rule-applied-cell"><span class="rule-main error-text">ISSN inválido</span><span class="rule-sub">Formato esperado: XXXX-XXXX</span></div>`;
  }
  if (isProvisionalResult(item) || displayStatus === 'NC') {
    return `<div class="rule-applied-cell"><span class="rule-main muted-text">Periódico não verificado</span><span class="rule-sub">${escapeHTML(item.classification?.justification || '')}</span></div>`;
  }

  const { jifPct, csPct } = getItemMetrics(item);
  const selected = item.classification?.selected_metric || 'none';
  const band = item.classification?.interval_label || '';

  if (selected === 'none' || displayStatus === 'C') {
    return `
      <div class="rule-applied-cell">
        <span class="rule-main">Sem JIF e sem CiteScore</span>
        <span class="rule-sub">Ausência de ambos os indicadores → <strong>Estrato C</strong></span>
      </div>
    `;
  }

  if (jifPct !== null && csPct !== null) {
    if (selected === 'citescore') {
      return `
        <div class="rule-applied-cell">
          <span class="rule-main">Maior percentil: <strong>CiteScore ${escapeHTML(fmtPct(csPct))}</strong></span>
          <span class="rule-sub">Superou JIF (${escapeHTML(fmtPct(jifPct))}) · Faixa ${escapeHTML(band)} → <strong>${escapeHTML(displayStatus)}</strong></span>
        </div>
      `;
    }
    if (selected === 'jif') {
      return `
        <div class="rule-applied-cell">
          <span class="rule-main">Maior percentil: <strong>JIF ${escapeHTML(fmtPct(jifPct))}</strong></span>
          <span class="rule-sub">Superou CiteScore (${escapeHTML(fmtPct(csPct))}) · Faixa ${escapeHTML(band)} → <strong>${escapeHTML(displayStatus)}</strong></span>
        </div>
      `;
    }
    return `
      <div class="rule-applied-cell">
        <span class="rule-main">Empate de percentil: <strong>${escapeHTML(fmtPct(csPct))}</strong></span>
        <span class="rule-sub">CiteScore e JIF iguais · Faixa ${escapeHTML(band)} → <strong>${escapeHTML(displayStatus)}</strong></span>
      </div>
    `;
  }

  if (csPct !== null) {
    return `
      <div class="rule-applied-cell">
        <span class="rule-main">Percentil CiteScore: <strong>${escapeHTML(fmtPct(csPct))}</strong></span>
        <span class="rule-sub">Sem JIF no JCR · Faixa ${escapeHTML(band)} → <strong>${escapeHTML(displayStatus)}</strong></span>
      </div>
    `;
  }

  if (jifPct !== null) {
    return `
      <div class="rule-applied-cell">
        <span class="rule-main">Percentil JIF: <strong>${escapeHTML(fmtPct(jifPct))}</strong></span>
        <span class="rule-sub">Sem CiteScore na Scopus · Faixa ${escapeHTML(band)} → <strong>${escapeHTML(displayStatus)}</strong></span>
      </div>
    `;
  }

  return `<div class="rule-applied-cell"><span class="rule-main">${escapeHTML(item.classification?.justification || '-')}</span></div>`;
}

function buildMetricCellHTML(metricValue, pctValue, label, isWinner, sourceLabel) {
  if (metricValue === null && pctValue === null) {
    return `
      <span class="metric-missing" data-tooltip="Periódico sem ${escapeHTML(label)} registrado.">
        —
      </span>
    `;
  }

  const pctStr = pctValue !== null ? escapeHTML(fmtPct(pctValue)) : '—';
  const valStr = metricValue !== null ? `${escapeHTML(label)}: ${escapeHTML(fmtNum(metricValue, 1))}` : `${escapeHTML(label)}: N/D`;
  const winnerBadge = isWinner ? '<span class="metric-winner-pill" title="Métrica de maior percentil usada na classificação">Usado</span>' : '';
  const apiTag = sourceLabel === 'Elsevier API' ? ' · API' : '';

  return `
    <div class="metric-cell-box${isWinner ? ' is-winner' : ''}">
      <div class="metric-pct-line">
        <span class="metric-pct-main">${pctStr}</span>
        ${winnerBadge}
      </div>
      <span class="metric-val-sub">${valStr}${escapeHTML(apiTag)}</span>
    </div>
  `;
}

/**
 * Renderiza a Tabela de Resultados com sanitização XSS.
 */
export function renderResultsTable() {
  const searchVal = dom.searchBox.value;
  const filterVal = dom.filterEstrato.value;
  const filterYearVal = dom.filterYear ? dom.filterYear.value : 'ALL';
  const sortVal = dom.sortBy ? dom.sortBy.value : 'relevance';
  const filtered = getFilteredItems(searchVal, filterVal, filterYearVal, sortVal);
  const showRank = sortVal === 'relevance' || sortVal === 'estrato' || sortVal === 'percentile';

  const dashboardItems = getFilteredItems('', 'ALL', filterYearVal);
  updateAnalytics(dashboardItems);

  dom.resultsTableBody.innerHTML = '';

  if (appState.classifiedItems.length === 0) {
    dom.resultsContainer.style.display = 'none';
    return;
  }

  dom.resultsContainer.style.display = 'block';

  if (filtered.length === 0) {
    dom.resultsTableBody.innerHTML = `
      <tr>
        <td colspan="6" style="text-align: center; color: var(--text-muted); padding: 30px;">
          Nenhum artigo correspondente aos filtros aplicados.
        </td>
      </tr>
    `;
    return;
  }

  filtered.forEach((item, index) => {
    const row = document.createElement('tr');
    const technicalError = isTechnicalError(item);
    const provisional = isProvisionalResult(item);
    const invalid = item.data_status === 'invalid';
    row.className = `animated-row${technicalError ? ' row-technical-error' : provisional || invalid ? ' row-pending' : item.data_status === 'partial' ? ' row-partial' : ''}`;

    const safeTitle = escapeHTML(item.title || 'Periódico sem título');
    const safeIssn = escapeHTML(item.issn || 'N/A');
    const safeEissn = item.eissn && item.eissn !== item.issn ? escapeHTML(item.eissn) : '';
    const actualEstrato = item.classification?.estrato || 'NC';
    const displayStatus = technicalError ? 'ERRO' : invalid ? 'INVÁLIDO' : provisional ? 'PENDENTE' : actualEstrato;
    const badgeClass = technicalError ? 'ERRO' : invalid ? 'INVALIDO' : provisional ? 'PENDENTE' : escapeHTML(actualEstrato);
    const relevanceTooltip = escapeHTML(formatRelevanceTooltip(item));
    const rankBadge = showRank
      ? `<span class="relevance-rank" data-tooltip="${relevanceTooltip}">#${index + 1}</span>`
      : '';

    let titleWarning = '';
    let reviewButton = '';
    if (item.unmatchedLattes) {
      row.classList.add('row-pending');
      titleWarning = `<span class="table-row-warning warning">
        <i data-lucide="alert-triangle"></i> Não encontrado na base
      </span>`;
    } else if (item.confidence === 'review') {
      row.classList.add('row-review');
      titleWarning = `<span class="table-row-warning review">
        <i data-lucide="help-circle"></i> Correspondência aproximada — revise
      </span>`;
      if (item.lattesCandidates && item.lattesCandidates.length > 0) {
        reviewButton = `<button type="button" class="btn-details btn-review-candidates" data-candidates="${escapeHTML(JSON.stringify(item.lattesCandidates))}" data-item-key="${escapeHTML((item.issn || '') + '|' + (item.title || ''))}">Trocar revista</button>`;
      }
    }

    const { jif, jifPct, cs, csPct } = getItemMetrics(item);
    const selectedMetric = item.classification?.selected_metric || 'none';
    const jifWins = !technicalError && !invalid && !provisional && (selectedMetric === 'jif' || selectedMetric === 'tie');
    const csWins = !technicalError && !invalid && !provisional && (selectedMetric === 'citescore' || selectedMetric === 'tie');

    const classificationTooltip = escapeHTML(formatClassificationTooltip(item, displayStatus));
    const jifCellHTML = buildMetricCellHTML(jif, jifPct, 'JIF', jifWins, item.jcr_source);
    const csCellHTML = buildMetricCellHTML(cs, csPct, 'CiteScore', csWins, item.citescore_source);
    const appliedRuleHTML = buildAppliedRuleHTML(item, displayStatus);

    row.innerHTML = `
      <td>
        <div class="table-title-cell" title="${safeTitle}">
          ${rankBadge}
          <div class="table-title-stack">
            <span>${safeTitle}</span>
            ${titleWarning}
            ${reviewButton}
          </div>
        </div>
      </td>
      <td class="issn-cell">
        <div>${safeIssn}</div>
        ${safeEissn ? `<div class="eissn-sub">e-ISSN: ${safeEissn}</div>` : ''}
      </td>
      <td>${jifCellHTML}</td>
      <td>${csCellHTML}</td>
      <td>${appliedRuleHTML}</td>
      <td>
        <div class="classification-cell">
          <div class="estrato-badge-container" data-tooltip="${classificationTooltip}" tabindex="0"
            aria-label="${escapeHTML(displayStatus)}. ${classificationTooltip}">
            <span class="estrato-badge ${badgeClass}">${escapeHTML(displayStatus)}</span>
            <i data-lucide="info" class="info-icon" aria-hidden="true"></i>
          </div>
          ${item.data_status === 'partial' && !provisional ? '<span class="partial-label">dados parciais</span>' : ''}
        </div>
      </td>
    `;

    dom.resultsTableBody.appendChild(row);

    const reviewCandidateButton = row.querySelector('.btn-review-candidates');
    if (reviewCandidateButton) {
      reviewCandidateButton.addEventListener('click', () => showLattesCandidatesModal(reviewCandidateButton));
    }
  });

  if (typeof lucide !== 'undefined') {
    lucide.createIcons({ node: dom.resultsTableBody });
  }
}

function showLattesCandidatesModal(btn) {
  const candidatesRaw = btn.getAttribute('data-candidates');
  const itemKeyRaw = btn.getAttribute('data-item-key');
  if (!candidatesRaw) return;

  let candidates = [];
  try { candidates = JSON.parse(candidatesRaw); } catch (_) { return; }

  let modal = lattesCandidatesModal;
  if (!modal) {
    modal = document.createElement('div');
    lattesCandidatesModal = modal;
    modal.id = 'lattes-candidates-modal';
    modal.className = 'search-modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'lattes-candidates-title');
    modal.innerHTML = `
      <div class="search-modal-card" style="max-width: 620px;">
        <div class="search-modal-header">
          <h2 id="lattes-candidates-title" class="search-modal-title">Confirmar revista correta</h2>
          <button id="btn-close-lattes-modal" class="btn-close-modal" aria-label="Fechar">&times;</button>
        </div>
        <p id="lattes-modal-subtitle" class="search-modal-subtitle" style="margin-bottom: 12px;"></p>
        <div style="max-height: 380px; overflow-y: auto;">
          <table style="width: 100%; border-collapse: collapse;">
            <thead>
              <tr style="text-align: left; font-size: 12px; color: var(--text-muted);">
                <th style="padding: 6px;">ISSN</th>
                <th style="padding: 6px;">Título</th>
                <th style="padding: 6px;">Score</th>
                <th style="padding: 6px;"></th>
              </tr>
            </thead>
            <tbody id="lattes-candidates-tbody"></tbody>
          </table>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    modal.querySelector('#btn-close-lattes-modal').addEventListener('click', () => {
      modal.classList.remove('active');
    });
    modal.addEventListener('click', (e) => {
      if (e.target === modal) modal.classList.remove('active');
    });
  }

  const [oldIssn, currentTitle] = (itemKeyRaw || '|').split('|');
  modal.querySelector('#lattes-modal-subtitle').textContent =
    `Correspondência aproximada para "${currentTitle}". Escolha o periódico correto:`;

  const tbody = modal.querySelector('#lattes-candidates-tbody');
  tbody.innerHTML = '';
  candidates.forEach(c => {
    const tr = document.createElement('tr');
    tr.style.borderBottom = '1px solid var(--panel-border)';
    tr.innerHTML = `
      <td style="padding: 8px 6px; font-family: monospace; font-size: 12px;">${escapeHTML(c.issn || '')}</td>
      <td style="padding: 8px 6px;">${escapeHTML(c.title || '')}</td>
      <td style="padding: 8px 6px; font-size: 12px; color: var(--text-muted);">${typeof c.score === 'number' ? Math.round(c.score * 100) + '%' : ''}</td>
      <td style="padding: 8px 6px; text-align: right;">
        <button type="button" class="btn btn-sm btn-choose-candidate" style="padding: 4px 10px; font-size: 12px;">Usar</button>
      </td>
    `;
    tr.querySelector('.btn-choose-candidate').addEventListener('click', () => {
      modal.classList.remove('active');
      window.dispatchEvent(new CustomEvent('lattes-reclassify', {
        detail: { oldIssn, newIssn: c.issn, newTitle: c.title }
      }));
    });
    tbody.appendChild(tr);
  });

  modal.classList.add('active');
}

/**
 * Exibe linhas esqueléticas (Skeleton Loader) na tabela de resultados.
 * @param {number} rowCount Quantidade de linhas de esqueleto a renderizar
 */
export function showTableSkeletons(rowCount = 3) {
  if (!dom.resultsTableBody) return;
  dom.resultsContainer.style.display = 'block';
  dom.resultsTableBody.innerHTML = '';

  for (let i = 0; i < rowCount; i++) {
    const row = document.createElement('tr');
    row.className = 'skeleton-row';
    row.innerHTML = `
      <td>
        <div style="display: flex; flex-direction: column; gap: 8px;">
          <div class="skeleton-bar title shimmer-effect"></div>
          <div class="skeleton-bar shimmer-effect" style="width: 80px; height: 14px;"></div>
        </div>
      </td>
      <td><div class="skeleton-bar issn shimmer-effect"></div></td>
      <td><div class="skeleton-bar metric shimmer-effect"></div></td>
      <td><div class="skeleton-bar metric shimmer-effect"></div></td>
      <td><div class="skeleton-bar shimmer-effect" style="width: 140px; height: 18px; border-radius: 4px;"></div></td>
      <td><div class="skeleton-bar badge shimmer-effect"></div></td>
    `;
    dom.resultsTableBody.appendChild(row);
  }
}
