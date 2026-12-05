import React, { useEffect, useRef, useState } from 'react';
import { Result } from 'antd';
import { useTabs } from './TabsContext';
import { useAuth } from './AuthProvider';
import PageRoutes from './PageRoutes';
import { TabActiveContext } from './keyboard';
import { onLiveEvent } from '../utils/live';
import { PanelBusyContext, type Busy } from './panelBusy';
import { useGrouping, useNumerals, useRounding } from '../utils/numerals';
import { TabScopeContext } from '../utils/persistentState';

const KEEP = 12;


const Panel = React.memo(function Panel(
  { id, path, active, blocked, busy, holder }: {
    id: string; path: string; active: boolean; blocked: boolean; busy: Busy;
    holder: (el: HTMLDivElement | null) => void;
  },
) {
  return (
    <div ref={holder} style={{ display: active ? 'block' : 'none', height: '100%' }}>
      {blocked ? (
        <Result status="403" title="ليس لديك صلاحية الوصول إلى هذه الصفحة"
          subTitle="تم حجبها من صلاحيات المستخدمين — اطلبها من مديرك إن كنت تحتاجها." />
      ) : (
        <TabScopeContext.Provider value={id}>
          <PanelBusyContext.Provider value={busy}>
            <TabActiveContext.Provider value={active}>
              <PageRoutes location={path} />
            </TabActiveContext.Provider>
          </PanelBusyContext.Provider>
        </TabScopeContext.Provider>
      )}
    </div>
  );
});

function isHidden(path: string, hidden?: string[]): boolean {
  if (!hidden?.length) return false;
  return hidden.includes(path) || hidden.includes(path.split('?')[0]);
}

const EDITING = /[?&](new|edit|doc|draft)=/;

const SCREEN_EDITING = (path: string, busy: Busy | undefined, node: HTMLDivElement | null | undefined) =>
  EDITING.test(path) || (busy?.count ?? 0) > 0 || !!node?.querySelector('.sale-doc');

export default function TabWorkspace() {
  const { tabs, activeId } = useTabs();
  const { user } = useAuth();

  const [recent, setRecent] = useState<string[]>(() => (activeId ? [activeId] : []));
  const [versions, setVersions] = useState<Record<string, number>>({});
  const stale = useRef<Set<string>>(new Set());
  const busy = useRef<Record<string, Busy>>({});
  const nodes = useRef<Record<string, HTMLDivElement | null>>({});
  const touched = useRef<Set<string>>(new Set());
  const holders = useRef<Record<string, (el: HTMLDivElement | null) => void>>({});
  const activeRef = useRef(activeId);
  activeRef.current = activeId;
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;

  const display = `${useNumerals()}|${useGrouping()}|${useRounding()}`;
  const shownDisplay = useRef(display);
  useEffect(() => {
    if (display === shownDisplay.current) return;
    shownDisplay.current = display;
    setVersions((v) => {
      const next = { ...v };
      tabsRef.current.forEach((t) => {
        if (!SCREEN_EDITING(t.path, busy.current[t.id], nodes.current[t.id])) {
          next[t.id] = (v[t.id] ?? 0) + 1;
        }
      });
      return next;
    });
  }, [display]);

  useEffect(() => onLiveEvent(() => {
    tabsRef.current.forEach((t) => { if (t.id !== activeRef.current) stale.current.add(t.id); });
  }), []);

  useEffect(() => {
    if (!activeId) return;
    setRecent((prev) => (prev[0] === activeId
      ? prev
      : [activeId, ...prev.filter((id) => id !== activeId)].slice(0, KEEP)));
    if (!stale.current.has(activeId)) return;
    stale.current.delete(activeId);
    const tab = tabsRef.current.find((t) => t.id === activeId);
    const node = nodes.current[activeId];
    if (!tab || touched.current.has(activeId)
      || SCREEN_EDITING(tab.path, busy.current[activeId], node)) return;
    setVersions((v) => ({ ...v, [activeId]: (v[activeId] ?? 0) + 1 }));
  }, [activeId]);

  const alive = tabs.filter((t) => recent.includes(t.id));

  return (
    <>
      {alive.map((t) => {
        if (!busy.current[t.id]) busy.current[t.id] = { count: 0 };
        if (!holders.current[t.id]) {
          const mark = () => { touched.current.add(t.id); };
          holders.current[t.id] = (el) => {
            const prev = nodes.current[t.id];
            if (prev && prev !== el) {
              prev.removeEventListener('pointerdown', mark, true);
              prev.removeEventListener('keydown', mark, true);
            }
            nodes.current[t.id] = el;
            touched.current.delete(t.id);
            if (el) {
              el.addEventListener('pointerdown', mark, true);
              el.addEventListener('keydown', mark, true);
            }
          };
        }
        return (
          <Panel key={`${t.id}:${versions[t.id] ?? 0}`} id={t.id} path={t.path} active={t.id === activeId}
            blocked={isHidden(t.path, user?.pages_hidden)} busy={busy.current[t.id]}
            holder={holders.current[t.id]} />
        );
      })}
    </>
  );
}
