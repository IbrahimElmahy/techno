export interface CustomerLinked {
  id: number;
  customer_id?: number | null;
  customer_name?: string | null;
  family?: string | null;
}

export function customerAccountLabel(a: CustomerLinked | undefined | null): string | null {
  if (!a?.customer_id || !a.customer_name) return null;
  return a.family ? `${a.customer_name} — ${a.family}` : a.customer_name;
}

type Opt = { value: any; label?: any; title?: any; search?: string; [k: string]: any };

function linkedOf(byId: Map<number, CustomerLinked>, o: Opt): CustomerLinked | undefined {
  const a = byId.get(Number(o.value));
  return a?.customer_id && a.customer_name ? a : undefined;
}

export function groupCustomerOptions<T extends Opt>(
  options: T[], accounts: CustomerLinked[] | Map<number, CustomerLinked>,
): any[] {
  const byId = accounts instanceof Map ? accounts : new Map(accounts.map((a) => [a.id, a]));
  const kids = new Map<number, T[]>();
  const order: (T | { group: number })[] = [];
  options.forEach((o) => {
    const a = linkedOf(byId, o);
    if (!a) { order.push(o); return; }
    const cid = a.customer_id as number;
    if (!kids.has(cid)) { kids.set(cid, []); order.push({ group: cid }); }
    kids.get(cid)!.push(o);
  });
  return order.map((o) => {
    if (!('group' in o)) return o;
    const list = kids.get(o.group)!;
    const name = String(linkedOf(byId, list[0])!.customer_name);
    if (list.length === 1) {
      const only = list[0];
      return { ...only, label: typeof only.label === 'string' ? name : only.label, title: name };
    }
    return {
      key: `customer-${o.group}`,
      label: name,
      title: name,
      search: list.map((k) => k.search || '').join(' '),
      options: list.map((k) => {
        const text = customerAccountLabel(linkedOf(byId, k)) ?? name;
        return { ...k, label: typeof k.label === 'string' ? text : k.label, title: text };
      }),
    };
  });
}

export function oneOptionPerCustomer<T extends Opt>(
  options: T[], accounts: CustomerLinked[] | Map<number, CustomerLinked>,
): { options: T[]; shownAs: Map<number, any> } {
  const byId = accounts instanceof Map ? accounts : new Map(accounts.map((a) => [a.id, a]));
  const firstOf = new Map<number, T>();
  const shownAs = new Map<number, any>();
  const out: T[] = [];
  options.forEach((o) => {
    const a = linkedOf(byId, o);
    if (!a) { out.push(o); return; }
    const cid = a.customer_id as number;
    const seen = firstOf.get(cid);
    if (seen) { shownAs.set(Number(o.value), seen.value); return; }
    const name = String(a.customer_name);
    const one = { ...o, label: name, title: name } as T;
    firstOf.set(cid, one);
    shownAs.set(Number(o.value), one.value);
    out.push(one);
  });
  byId.forEach((a) => {
    if (!a.customer_id || shownAs.has(a.id)) return;
    const seen = firstOf.get(a.customer_id);
    if (seen) shownAs.set(a.id, seen.value);
  });
  return { options: out, shownAs };
}
