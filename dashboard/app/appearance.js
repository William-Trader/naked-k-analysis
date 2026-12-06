const KEY = 'nka-appearance-v1';
const modes = new Set(['dark','light','system']);
const system = window.matchMedia('(prefers-color-scheme: light)');
let choice = 'dark';
try {
  const saved = localStorage.getItem(KEY);
  if (modes.has(saved)) choice = saved;
} catch (_) {}

const palettes = {
  dark: {bg:'#0c1521',line:'#25364a',grid:'#1b283b',cross:'#405672',crossLabel:'#1b2a3c',
    text:'#95adc7',muted:'#8b9fb7', tag:'#101c2bed',up:'#42d6a2',down:'#ff7e86',
    gold:'#79d5ff',blue:'#a596f9',violet:'#a99bff',amber:'#eec58d',support:'#59bc97',
    resistance:'#df9879',risk:'#ff9a65',signal:'#ffbd74'},
  light: {bg:'#fbfcfd',line:'#cbd5e0',grid:'#e4eaf0',cross:'#64788e',crossLabel:'#3a4e63',
    text:'#4c5e73',muted:'#53667b',tag:'#fdfefef5',up:'#117457',down:'#b12d43',
    gold:'#155d88',blue:'#6249a4',violet:'#653fa8',amber:'#8a510e',support:'#196c52',
    resistance:'#9a4b29',risk:'#ab531f',signal:'#9c561e'}
};

function apply() {
  const effective = choice === 'system' ? (system.matches ? 'light' : 'dark') : choice;
  if (document.documentElement.dataset.theme !== effective) {
    document.documentElement.dataset.theme = effective;
    window.dispatchEvent(new Event('nka-appearance'));
  }
}

system.addEventListener('change', apply);
window.addEventListener('storage', event => {
  if (event.key === KEY) {
    choice = modes.has(event.newValue) ? event.newValue : 'dark';
    apply();
  }
});
apply();

export function appearance() { return choice; }
export function palette() { return palettes[document.documentElement.dataset.theme] || palettes.dark; }
export function setAppearance(mode) {
  if (!modes.has(mode)) return;
  choice = mode;
  try { localStorage.setItem(KEY, mode); } catch (_) {}
  apply();
}

export function chartTheme(color = palette()) {
  return {
    layout: {background:{type:'solid',color:color.bg},textColor:color.text},
    grid: {vertLines:{color:color.grid},horzLines:{color:color.grid}},
    rightPriceScale: {borderColor:color.line},
    timeScale: {borderColor:color.line},
    crosshair: {vertLine:{color:color.cross,labelBackgroundColor:color.crossLabel},
      horzLine:{color:color.cross,labelBackgroundColor:color.crossLabel}}
  };
}
