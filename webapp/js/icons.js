// Иконки 24×24, обводка цветом текста.
const PATHS = {
  sale: 'M5 3h14v18l-2.5-1.8L14 21l-2-1.8L10 21l-2.5-1.8L5 21zM9 8h6M9 12h6',
  products: 'M3.5 8 12 3.5 20.5 8v8L12 20.5 3.5 16zM3.5 8 12 12.5 20.5 8M12 12.5v8',
  receipt: 'M12 3v11M7.5 9.5 12 14l4.5-4.5M4 15v5h16v-5',
  more: 'M4 7h16M4 12h16M4 17h10',
  search: 'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM15.5 15.5 20.5 20.5',
  camera: 'M4 8V5h3M17 5h3v3M20 16v3h-3M7 19H4v-3M8 8.5v7M11 8.5v7M13.5 8.5v7M16 8.5v7',
  camera_off: 'M6 6l12 12M18 6 6 18',
  close: 'M7 7l10 10M17 7 7 17',
  back: 'M14.5 5 7.5 12l7 7',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  next: 'M9.5 5.5 16 12l-6.5 6.5',
  cash_uzs: 'M3 7h18v10H3zM12 9.7a2.3 2.3 0 1 0 0 4.6 2.3 2.3 0 0 0 0-4.6zM6 10v4M18 10v4',
  cash_usd: 'M12 3.5v17M16 7.5c-.8-1.2-2.2-1.8-4-1.8-2.3 0-4 1.1-4 3s1.500 2.700 4 3.200c2.600.500 4.200 1.300 4.200 3.300s-1.800 3.200-4.200 3.200c-2 0-3.600-.7-4.400-2.100',
  card: 'M3 6h18v12H3zM3 10h18M6.500 14.500h4',
  debt: 'M5 3.500h11l3 3v14H5zM8.500 9h7M8.500 12.500h7M8.500 16h4',
  sales: 'M5 3h14v18l-2.500-1.800L14 21l-2-1.800L10 21l-2.500-1.800L5 21zM15 9.500H9.500M11.500 7.500l-2 2 2 2',
  inventory: 'M8 4h8v3H8zM8 5.500H5v15h14v-15h-3M8.500 13.500l2.500 2.500 4.500-5',
  writeoff: 'M4.500 7h15M9 7V4h6v3M6.500 7l1 13.500h9l1-13.500M10 11v5.500M14 11v5.500',
  reports: 'M4 20.500h16M6.500 17v-5M12 17V5M17.500 17V9',
  sellers: 'M9 4.500a3.500 3.500 0 1 0 0 7 3.500 3.500 0 0 0 0-7zM2.500 20c.5-3.700 3-5.500 6.500-5.500s6 1.800 6.500 5.500M16 5a3.200 3.200 0 0 1 0 6M18 14.800c2 .7 3.200 2.400 3.500 5.200',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM9 15a2 2 0 1 0 0 4 2 2 0 0 0 0-4z',
  rate: 'M4 9h14l-3.500-3.500M20 15H6l3.500 3.500',
  close_day: 'M19.500 14.500A8 8 0 0 1 9.500 4.500a8 8 0 1 0 10 10z',
  check: 'M5 12.500l4.500 4.500L19 7.500',
  warn: 'M12 4 21 20H3zM12 10v4.500M12 17.200v.3',
};
const NS = 'http://www.w3.org/2000/svg';

export function icon(name) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'ico');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(NS, 'path');
  path.setAttribute('d', PATHS[name] || PATHS.more);
  svg.append(path);
  return svg;
}
