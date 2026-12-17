const paths:Record<string,string> = {
 layers:"M12 3 2 8l10 5 10-5-10-5ZM3 12l9 4.5 9-4.5M3 16l9 4.5 9-4.5",
 sliders:"M4 6h6m4 0h6M4 12h10m4 0h2M4 18h2m4 0h10M10 3v6m4 0v6M6 15v6",
 check:"M9 4H5v16h14V4h-4M9 3h6v4H9zM8 13l3 3 5-6",
 activity:"M2 12h5l3-8 4 16 3-8h5", chart:"M4 3v17h17M7 15l4-5 3 2 6-7",
 import:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5", workshop:"m5 20 6-6m2-3 5-6M4 5l3-2 3 3-1 3 9 9-2 2-9-9-3-1z",
 nodes:"M3 4h6v5H3zM15 15h6v5h-6zM6 9v8h9", play:"m7 4 13 8-13 8z",
 book:"M4 4h14a2 2 0 0 1 2 2v14H6a2 2 0 0 1-2-2V4ZM8 4v16",
 box:"M3 6h18v14H3zM8 6V4h8v2M3 11h18m-11 0v2h4v-2",
 expand:"M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5", collapse:"M3 8h5V3m8 0v5h5M8 21v-5H3m13 5v-5h5",
 arrow:"M4 12h15m-6-6 6 6-6 6", down:"m6 9 6 6 6-6", plus:"M12 5v14M5 12h14", x:"m6 6 12 12M6 18 18 6",
 search:"M15.5 15.5 21 21M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0", refresh:"M20 4v5h-5M4 20v-5h5M5 9a7.5 7.5 0 0 1 13-4l2 4M4 15l2 4a7.5 7.5 0 0 0 13-4",
 menu:"M3 6h18M3 12h18M3 18h18", pulse:"m2 14 5-2 3-7 4 13 3-7 5-2", info:"M12 10v7m0-11v1m9 5a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
 server:"M3 4h18v6H3zM3 14h18v6H3zM6 7h2m-2 10h2", library:"M3 4h4v16H3zM10 4h3v16h-3zm5 1 3-1 4 15-3 1z",
};
export default function Icon({name,size=19}:{name:string;size?:number}) {return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name] || paths.layers}/></svg>}
