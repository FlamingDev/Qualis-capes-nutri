/**
 * Estado centralizado da aplicação.
 * Responsável por gerenciar os dados classificados e o resumo do banco de dados.
 */

const ESTRATO_WEIGHTS = { A1: 100, A2: 85, A3: 70, A4: 55, A5: 40, A6: 25, A7: 10, A8: 5, C: 0, NC: 0 };

/**
 * Extrai de forma normalizada as métricas de Nutrição (JIF, CiteScore e percentis) de um item.
 */
export function getItemMetrics(item) {
  const jif = typeof item?.jif === 'number' ? item.jif : (typeof item?.jcr === 'number' ? item.jcr : null);
  const jifPct = typeof item?.jif_percentile === 'number' ? item.jif_percentile : null;
  const cs = typeof item?.citescore === 'number' ? item.citescore : (typeof item?.citeScore === 'number' ? item.citeScore : null);
  const csPct = typeof item?.citescore_percentile === 'number' ? item.citescore_percentile : null;
  const pcts = [jifPct, csPct].filter(v => v !== null);
  const maxPct = typeof item?.max_percentile === 'number'
    ? item.max_percentile
    : (pcts.length > 0 ? Math.max(...pcts) : null);
  return { jif, jifPct, cs, csPct, maxPct };
}

export function isTechnicalError(item) {
  return item?.data_status === 'error';
}

export function isProvisionalResult(item) {
  return item?.data_status === 'partial' && item?.classification?.estrato === 'NC';
}

export function isNonConclusiveResult(item) {
  return isTechnicalError(item) || isProvisionalResult(item) || item?.data_status === 'invalid';
}

const appState = {
  classifiedItems: [],
  comparisonProfiles: [],
  dbSummary: { total: 0, items: [] },
  charts: {
    qualis: null,
    indexers: null,
    publicationsYear: null,
    qualisEvolution: null,
    radar: null,
    comparisonEstrato: null
  }
};

/**
 * Calcula um score de relevância para desempate dentro do mesmo estrato.
 * O estrato domina; JCR, CiteScore, indexadores e CUIDEN refinam a ordenação.
 * @param {Object} item Item classificado
 * @returns {number} Score numérico (maior = mais relevante)
 */
export function computeRelevanceScore(item) {
  const estrato = item.classification?.estrato || 'NC';
  const base = ESTRATO_WEIGHTS[estrato] ?? 0;
  const { jif, cs, maxPct } = getItemMetrics(item);
  const pctScore = maxPct ?? 0;
  const jifScore = jif ?? 0;
  const csScore = cs ?? 0;

  return base * 100000 + pctScore * 1000 + csScore * 10 + jifScore * 10;
}

/**
 * Ordena itens classificados conforme o critério selecionado.
 * @param {Object[]} items Itens a ordenar
 * @param {string} sortVal Critério ('recent' | 'relevance' | 'estrato' | 'percentile' | 'jcr' | 'citescore')
 * @returns {Object[]} Cópia ordenada
 */
export function sortItems(items, sortVal = 'recent') {
  const sorted = [...items];

  switch (sortVal) {
    case 'relevance':
      sorted.sort((a, b) => computeRelevanceScore(b) - computeRelevanceScore(a));
      break;
    case 'estrato':
      sorted.sort((a, b) => {
        const rankOrder = { A1: 9, A2: 8, A3: 7, A4: 6, A5: 5, A6: 4, A7: 3, A8: 2, C: 1, NC: 0 };
        const diff = (rankOrder[b.classification?.estrato] ?? 0)
          - (rankOrder[a.classification?.estrato] ?? 0);
        return diff !== 0 ? diff : computeRelevanceScore(b) - computeRelevanceScore(a);
      });
      break;
    case 'percentile':
      sorted.sort((a, b) => (getItemMetrics(b).maxPct ?? -1) - (getItemMetrics(a).maxPct ?? -1));
      break;
    case 'jcr':
      sorted.sort((a, b) => (getItemMetrics(b).jif ?? -1) - (getItemMetrics(a).jif ?? -1));
      break;
    case 'citescore':
      sorted.sort((a, b) => (getItemMetrics(b).cs ?? -1) - (getItemMetrics(a).cs ?? -1));
      break;
    default:
      break;
  }

  return sorted;
}

/**
 * Adiciona ou atualiza um item classificado no estado.
 * Se o item já existir (mesmo ISSN + título), ele é sobrescrito.
 * @param {Object} item Item classificado retornado pelo enrichAndClassify
 */
export function addClassifiedItem(item) {
  const index = appState.classifiedItems.findIndex(
    existing => existing.issn === item.issn && existing.title === item.title
  );
  if (index !== -1) {
    appState.classifiedItems[index] = item;
  } else {
    appState.classifiedItems.unshift(item);
  }
  persistResults();
}

/**
 * Limpa todos os itens classificados do estado.
 */
export function clearClassifiedItems() {
  appState.classifiedItems = [];
  sessionStorage.removeItem('qualis_results');
}

/**
 * Retorna os itens classificados aplicando filtros de busca, estrato e ano/quadriênio.
 * @param {string} searchVal Texto de busca (título ou ISSN)
 * @param {string} filterVal Estrato selecionado ('ALL' ou 'A1'..'NC')
 * @param {string} filterYearVal Ano ou Quadriênio selecionado ('ALL' ou '2025-2028' ou '2021-2024' ou '2017-2020')
 * @param {string} sortVal Critério de ordenação ('recent' | 'relevance' | 'estrato' | 'jcr' | 'citescore' | 'indexers')
 * @returns {Object[]} Itens filtrados e ordenados
 */
export function getFilteredItems(searchVal = '', filterVal = 'ALL', filterYearVal = 'ALL', sortVal = 'recent') {
  const search = searchVal.toLowerCase().trim();
  const filtered = appState.classifiedItems.filter(item => {
    const matchesSearch = String(item.issn || '').toLowerCase().includes(search) ||
      String(item.title || '').toLowerCase().includes(search);
    const matchesFilter = filterVal === 'ALL'
      || (filterVal === 'PENDING' && isNonConclusiveResult(item))
      || (filterVal !== 'PENDING' && !isNonConclusiveResult(item) && item.classification?.estrato === filterVal);
    
    let matchesYear = true;
    if (filterYearVal !== 'ALL') {
      const year = parseInt(item.year, 10);
      const periodMatch = /^(\d{4})-(\d{4})$/.exec(filterYearVal);
      if (periodMatch) {
        const start = Number(periodMatch[1]);
        const end = Number(periodMatch[2]);
        matchesYear = Number.isInteger(year) && year >= start && year <= end;
      } else {
        matchesYear = year === parseInt(filterYearVal, 10);
      }
    }
    
    return matchesSearch && matchesFilter && matchesYear;
  });

  return sortItems(filtered, sortVal);
}

/**
 * Persiste os resultados classificados no sessionStorage.
 */
function persistResults() {
  try {
    sessionStorage.setItem('qualis_results', JSON.stringify(appState.classifiedItems));
  } catch (e) {
    // sessionStorage cheio ou indisponível — falha silenciosa aceitável
    console.warn('[Persistência] Falha ao salvar resultados no sessionStorage:', e.message);
  }
}

/**
 * Restaura os resultados classificados do sessionStorage, se houver.
 */
export function restoreResults() {
  try {
    const saved = sessionStorage.getItem('qualis_results');
    if (saved) {
      appState.classifiedItems = JSON.parse(saved);
    }
  } catch (e) {
    console.warn('[Persistência] Falha ao restaurar resultados:', e.message);
  }
}

/**
 * Define os perfis de comparação no estado.
 * @param {Object[]} profiles Array de { name: string, items: Object[] }
 */
export function setComparisonProfiles(profiles) {
  appState.comparisonProfiles = profiles;
  persistComparison();
}

/**
 * Limpa os perfis de comparação.
 */
export function clearComparisonProfiles() {
  appState.comparisonProfiles = [];
  sessionStorage.removeItem('qualis_comparison');
}

/**
 * Restaura os perfis de comparação do sessionStorage.
 */
export function restoreComparisonProfiles() {
  try {
    const saved = sessionStorage.getItem('qualis_comparison');
    if (saved) {
      appState.comparisonProfiles = JSON.parse(saved);
    }
  } catch (e) {
    console.warn('[Persistência] Falha ao restaurar comparação:', e.message);
  }
}

function persistComparison() {
  try {
    sessionStorage.setItem('qualis_comparison', JSON.stringify(appState.comparisonProfiles));
  } catch (e) {
    console.warn('[Persistência] Falha ao salvar comparação:', e.message);
  }
}

export default appState;
