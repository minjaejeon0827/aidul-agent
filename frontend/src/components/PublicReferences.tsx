import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { ApiError, describeError, type ApiClient, type ReferenceCard, type ReferenceList } from "../api";

/* '참고' — 공공 Open API 에서 함께 찾아본 정보.
   규칙: 카드마다 Open API 서비스 이름·기관·기준 날짜를 꼭 적어요(출처 표시). 추천 문장·그림 맞히기 결과와는 따로 보여 주고,
   불러오지 못하면 '참고' 칸만 조용히 숨겨요(본 기능을 막지 않음). 링크는 서버가 https 만 남긴 것만 새 창으로 열어요. */

function formatDay(iso: string | null): string {
  if (!iso) return "";
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return match ? `${match[1]}년 ${Number(match[2])}월 ${Number(match[3])}일` : "";
}

export function PublicReferences({
  api,
  load,
  onUnauthorized,
  lede = "공공 데이터에서 함께 찾아본 정보예요.",
}: {
  api: ApiClient;
  load: () => Promise<ReferenceList>;
  onUnauthorized?: () => void;
  lede?: string;
}) {
  const [cards, setCards] = useState<ReferenceCard[] | null>(null);
  const headingId = useId();
  // 화면은 추천·놀이마다 key 를 바꿔 이 칸을 새로 그립니다 — 그래서 처음 받은 load 만 한 번 부릅니다.
  const loadRef = useRef(load);
  const unauthorizedRef = useRef(onUnauthorized);

  useEffect(() => {
    let alive = true;
    setCards(null);
    loadRef.current()
      .then((res) => alive && setCards(res.cards))
      .catch((err) => {
        if (err instanceof ApiError && err.statusCode === 401) unauthorizedRef.current?.();
        if (alive) setCards([]); // '참고'는 덧붙임 정보라 실패해도 본 화면은 그대로
      });
    return () => {
      alive = false;
    };
  }, []);

  if (!cards || cards.length === 0) return null;
  return (
    <section className="references" aria-labelledby={headingId}>
      <h2 id={headingId} className="references__title">
        참고
      </h2>
      <p className="references__lede">{lede}</p>
      <ul className="references__list">
        {cards.map((card) => (
          <li key={card.key}>
            <ReferenceCardView api={api} card={card} onUnauthorized={onUnauthorized} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function ReferenceCardView({
  api,
  card: initial,
  onUnauthorized,
}: {
  api: ApiClient;
  card: ReferenceCard;
  onUnauthorized?: () => void;
}) {
  const [card, setCard] = useState(initial);
  const [region, setRegion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);
  const selectId = useId();

  async function findCenters(event: FormEvent) {
    event.preventDefault();
    if (!region) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.youthCenters(region);
      setCard({ ...res.card, finder: initial.finder });
      setSearched(true);
    } catch (err) {
      if (err instanceof ApiError && err.statusCode === 401) onUnauthorized?.();
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="ref-card">
      <h3 className="ref-card__title">{card.title}</h3>
      <p className="ref-card__desc">{card.description}</p>
      {initial.finder && (
        <form className="ref-card__finder" onSubmit={findCenters}>
          <label htmlFor={selectId}>지역</label>
          <select id={selectId} value={region} onChange={(e) => setRegion(e.target.value)}>
            <option value="">시·도 고르기</option>
            {initial.finder.regions.map((r) => (
              <option key={r.code} value={r.code}>
                {r.label}
              </option>
            ))}
          </select>
          <button type="submit" className="button button--small" disabled={!region || busy}>
            {busy ? "찾는 중…" : "센터 찾기"}
          </button>
        </form>
      )}
      {error && (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      )}
      {card.items.length > 0 && (
        <ul className="ref-card__items">
          {card.items.map((item, i) => (
            <li key={`${item.title}-${i}`}>
              {item.url ? (
                <a href={item.url} target="_blank" rel="noopener noreferrer">
                  {item.title}
                </a>
              ) : (
                <span className="ref-card__name">{item.title}</span>
              )}
              {item.subtitle && <span className="ref-card__sub">{item.subtitle}</span>}
            </li>
          ))}
        </ul>
      )}
      {searched && card.items.length === 0 && <p className="hint">그 지역 센터를 찾지 못했어요. 1388 로 전화하면 가까운 곳을 알려 줘요.</p>}
      <p className="ref-card__source">
        <span className="ref-card__label">출처</span>
        <span className="ref-card__service">{card.service}</span>
        <span className="ref-card__provider">
          {card.provider}, 공공데이터 Open API {card.number}번{card.as_of ? `, ${formatDay(card.as_of)} 기준` : ""}
        </span>
      </p>
      {card.stale && (
        <p className="ref-card__stale">기관 서버가 지금 응답하지 않아 전에 저장해 둔 정보를 보여 드려요.</p>
      )}
      {card.license_note && <p className="ref-card__license">이용 조건: {card.license_note}</p>}
    </article>
  );
}
