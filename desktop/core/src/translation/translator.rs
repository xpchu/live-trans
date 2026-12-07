//! Translates finished sentences in order, and the unfinished one whenever there is time.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::runtime::Handle;
use tokio::sync::{watch, Notify};
use uuid::Uuid;

use super::{
    system_prompt, HistoryItem, TranslationError, TranslationService, HISTORY_AFTER_TRIM, MAX_HISTORY_SEGMENTS, MIN_PARTIAL_BYTES,
    NOTHING_TO_TRANSLATE,
};

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    /// A translation of the unfinished sentence.
    Partial(String),
    /// The translation of these finished sentences, shown under the last of them.
    Final {
        ids: Vec<Uuid>,
        translation: String,
    },
    Failed {
        ids: Vec<Uuid>,
        error: TranslationError,
    },
    /// Something wrong with the service, reported while translating unfinished text.
    Problem(TranslationError),
}

type Report = Box<dyn Fn(Event) + Send + Sync>;

struct State {
    history: Vec<HistoryItem>,
    finals: Vec<(Uuid, String)>,
    partial: String,
    last_partial: String,
    partial_cancel: Option<Arc<Notify>>,
    running: bool,
}

struct Shared {
    service: Arc<dyn TranslationService>,
    system: String,
    report: Report,
    state: Mutex<State>,
    idle: watch::Sender<bool>,
    runtime: Handle,
}

/// Cheap to clone; every clone is the same translator.
#[derive(Clone)]
pub struct Translator {
    shared: Arc<Shared>,
}

enum Job {
    Final(Vec<(Uuid, String)>),
    Partial(String, Arc<Notify>),
}

impl Translator {
    /// Must be called inside a Tokio runtime, where the translation work then runs.
    pub fn new(
        service: Arc<dyn TranslationService>,
        target: &str,
        history: Vec<HistoryItem>,
        report: impl Fn(Event) + Send + Sync + 'static,
    ) -> Self {
        Self::with_runtime(service, target, history, report, Handle::current())
    }

    pub fn with_runtime(
        service: Arc<dyn TranslationService>,
        target: &str,
        history: Vec<HistoryItem>,
        report: impl Fn(Event) + Send + Sync + 'static,
        runtime: Handle,
    ) -> Self {
        let (idle, _) = watch::channel(true);
        Translator {
            shared: Arc::new(Shared {
                service,
                system: system_prompt(target),
                report: Box::new(report),
                state: Mutex::new(State {
                    history,
                    finals: Vec::new(),
                    partial: String::new(),
                    last_partial: String::new(),
                    partial_cancel: None,
                    running: false,
                }),
                idle,
                runtime,
            }),
        }
    }

    pub fn system(&self) -> &str {
        &self.shared.system
    }

    pub fn service(&self) -> Arc<dyn TranslationService> {
        self.shared.service.clone()
    }

    /// Translate a finished sentence. Takes priority over any unfinished text.
    pub fn submit(&self, id: Uuid, text: &str) {
        let mut state = self.shared.state.lock().unwrap();
        state.finals.push((id, text.to_string()));
        state.partial.clear();
        if let Some(cancel) = state.partial_cancel.take() {
            cancel.notify_one();
        }
        self.wake(&mut state);
    }

    /// Set the unfinished text. Only the latest version is ever translated.
    pub fn update_partial(&self, text: &str) {
        let mut state = self.shared.state.lock().unwrap();
        if text == state.last_partial {
            return;
        }
        state.last_partial = text.to_string();
        state.partial = if text.len() >= MIN_PARTIAL_BYTES { text.to_string() } else { String::new() };
        self.wake(&mut state);
    }

    /// Stop what is unfinished, and wait for finished sentences to be translated.
    pub async fn finish(&self) {
        let mut idle = self.shared.idle.subscribe();
        {
            let mut state = self.shared.state.lock().unwrap();
            state.partial.clear();
            state.last_partial.clear();
            if let Some(cancel) = state.partial_cancel.take() {
                cancel.notify_one();
            }
        }
        let _ = idle.wait_for(|&idle| idle).await;
    }

    fn wake(&self, state: &mut State) {
        if state.running || (state.finals.is_empty() && state.partial.is_empty()) {
            return;
        }
        state.running = true;
        self.shared.idle.send_replace(false);
        let shared = self.shared.clone();
        self.shared.runtime.spawn(run(shared));
    }
}

async fn run(shared: Arc<Shared>) {
    loop {
        let job = {
            let mut state = shared.state.lock().unwrap();
            if !state.finals.is_empty() {
                // If speech outpaces the service, merge the backlog into one request so the
                // subtitles catch up instead of falling further behind.
                Job::Final(std::mem::take(&mut state.finals))
            } else if !state.partial.is_empty() {
                let cancel = Arc::new(Notify::new());
                state.partial_cancel = Some(cancel.clone());
                Job::Partial(std::mem::take(&mut state.partial), cancel)
            } else {
                state.running = false;
                shared.idle.send_replace(true);
                return;
            }
        };
        match job {
            Job::Final(batch) => translate_final(&shared, batch).await,
            Job::Partial(text, cancel) => {
                translate_partial(&shared, &text, &cancel).await;
                let mut state = shared.state.lock().unwrap();
                if state.partial_cancel.as_ref().is_some_and(|current| Arc::ptr_eq(current, &cancel)) {
                    state.partial_cancel = None;
                }
            }
        }
    }
}

async fn translate_final(shared: &Shared, batch: Vec<(Uuid, String)>) {
    let ids: Vec<Uuid> = batch.iter().map(|(id, _)| *id).collect();
    let text = batch.iter().map(|(_, text)| text.as_str()).collect::<Vec<_>>().join(" ");
    let mut attempts = 0;
    loop {
        let history = shared.state.lock().unwrap().history.clone();
        match shared.service.translate(&shared.system, &text, &history, true).await {
            Ok(result) => {
                let translation = if result == NOTHING_TO_TRANSLATE { String::new() } else { result };
                {
                    let mut state = shared.state.lock().unwrap();
                    if !translation.is_empty() {
                        state.history.push(HistoryItem::new(text.clone(), translation.clone()));
                    }
                    // History only grows between trims, so its prefix stays cached. Dropping one
                    // old segment per request would change the prefix and miss every time.
                    if state.history.len() >= MAX_HISTORY_SEGMENTS {
                        let drop = state.history.len() - HISTORY_AFTER_TRIM;
                        state.history.drain(..drop);
                    }
                }
                (shared.report)(Event::Final { ids, translation });
                return;
            }
            Err(TranslationError::Service(_)) if attempts < 2 => {
                attempts += 1;
                tokio::time::sleep(Duration::from_secs(attempts)).await;
            }
            Err(error) => {
                (shared.report)(Event::Failed { ids, error });
                return;
            }
        }
    }
}

async fn translate_partial(shared: &Shared, text: &str, cancel: &Notify) {
    let history = shared.state.lock().unwrap().history.clone();
    let result = tokio::select! {
        result = shared.service.translate(&shared.system, text, &history, false) => result,
        _ = cancel.notified() => return,
    };
    match result {
        Ok(result) => {
            // With finished sentences waiting or nothing unfinished, this result has nothing to show.
            {
                let state = shared.state.lock().unwrap();
                if !state.finals.is_empty() || state.last_partial.is_empty() {
                    return;
                }
            }
            (shared.report)(Event::Partial(if result == NOTHING_TO_TRANSLATE { String::new() } else { result }));
        }
        Err(TranslationError::Service(_)) => {} // the next version of the text will try again
        Err(error) => (shared.report)(Event::Problem(error)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::translation::ModelInfo;
    use async_trait::async_trait;

    #[derive(Default)]
    struct FakeService {
        requests: Mutex<Vec<(String, Vec<HistoryItem>, bool)>>,
        failures_left: Mutex<usize>,
        delay: Duration,
    }

    #[async_trait]
    impl TranslationService for FakeService {
        async fn translate(&self, _system: &str, text: &str, history: &[HistoryItem], is_final: bool) -> Result<String, TranslationError> {
            self.requests.lock().unwrap().push((text.to_string(), history.to_vec(), is_final));
            tokio::time::sleep(self.delay).await;
            let mut failures = self.failures_left.lock().unwrap();
            if *failures > 0 {
                *failures -= 1;
                return Err(TranslationError::Service("busy".into()));
            }
            Ok(format!("[{text}]"))
        }

        async fn list_models(&self) -> Result<Vec<ModelInfo>, TranslationError> {
            Ok(Vec::new())
        }
    }

    fn setup(service: FakeService, history: Vec<HistoryItem>) -> (Arc<FakeService>, Translator, Arc<Mutex<Vec<Event>>>) {
        let service = Arc::new(service);
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let translator = Translator::new(service.clone(), "Chinese", history, move |event| sink.lock().unwrap().push(event));
        (service, translator, events)
    }

    fn texts(service: &FakeService) -> Vec<String> {
        service.requests.lock().unwrap().iter().map(|(text, _, _)| text.clone()).collect()
    }

    #[tokio::test]
    async fn finished_sentences_are_translated_in_order_with_history() {
        let (service, translator, events) = setup(FakeService::default(), Vec::new());
        let id = Uuid::new_v4();
        translator.submit(id, "one");
        translator.finish().await;
        translator.submit(Uuid::new_v4(), "two");
        translator.finish().await;
        assert_eq!(texts(&service), vec!["one", "two"]);
        assert_eq!(service.requests.lock().unwrap()[1].1, vec![HistoryItem::new("one", "[one]")]);
        assert_eq!(events.lock().unwrap()[0], Event::Final { ids: vec![id], translation: "[one]".into() });
    }

    #[tokio::test]
    async fn a_translator_continues_from_the_history_it_is_given() {
        let earlier = vec![HistoryItem::new("before", "[before]")];
        let (service, translator, _) = setup(FakeService::default(), earlier.clone());
        translator.submit(Uuid::new_v4(), "next");
        translator.finish().await;
        assert_eq!(service.requests.lock().unwrap()[0].1, earlier);
    }

    #[tokio::test]
    async fn a_backlog_is_merged_into_one_request() {
        let (service, translator, events) = setup(FakeService { delay: Duration::from_millis(100), ..Default::default() }, Vec::new());
        translator.submit(Uuid::new_v4(), "one");
        tokio::time::sleep(Duration::from_millis(30)).await;
        let (second, third) = (Uuid::new_v4(), Uuid::new_v4());
        translator.submit(second, "two");
        translator.submit(third, "three");
        translator.finish().await;
        assert_eq!(texts(&service), vec!["one", "two three"]);
        let second_event = events.lock().unwrap()[1].clone();
        match second_event {
            Event::Final { ids, .. } => assert_eq!(ids, vec![second, third]),
            other => panic!("{other:?}"),
        }
    }

    #[tokio::test(start_paused = true)]
    async fn a_busy_service_is_retried_for_finals_only() {
        let (service, translator, events) = setup(FakeService { failures_left: Mutex::new(1), ..Default::default() }, Vec::new());
        translator.submit(Uuid::new_v4(), "one");
        translator.finish().await;
        assert_eq!(service.requests.lock().unwrap().len(), 2);
        assert!(matches!(events.lock().unwrap()[0], Event::Final { .. }));
    }

    #[tokio::test(start_paused = true)]
    async fn a_service_that_stays_busy_fails_the_sentence() {
        let (service, translator, events) = setup(FakeService { failures_left: Mutex::new(5), ..Default::default() }, Vec::new());
        translator.submit(Uuid::new_v4(), "one");
        translator.finish().await;
        assert_eq!(service.requests.lock().unwrap().len(), 3);
        assert!(matches!(events.lock().unwrap()[0], Event::Failed { error: TranslationError::Service(_), .. }));
    }

    #[tokio::test]
    async fn short_partials_are_not_sent_and_finals_cancel_partials() {
        let (service, translator, events) = setup(FakeService { delay: Duration::from_millis(200), ..Default::default() }, Vec::new());
        translator.update_partial("hi");
        tokio::time::sleep(Duration::from_millis(20)).await;
        assert!(service.requests.lock().unwrap().is_empty());
        translator.update_partial("a long enough partial");
        tokio::time::sleep(Duration::from_millis(20)).await;
        translator.submit(Uuid::new_v4(), "done");
        translator.finish().await;
        let all = events.lock().unwrap();
        assert_eq!(all.len(), 1, "{all:?}");
        assert!(matches!(all[0], Event::Final { .. }));
    }

    #[tokio::test]
    async fn a_partial_is_shown_while_speech_continues() {
        let (_, translator, events) = setup(FakeService::default(), Vec::new());
        translator.update_partial("a long enough partial");
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert_eq!(events.lock().unwrap().as_slice(), &[Event::Partial("[a long enough partial]".into())]);
        // The same text again is not sent again.
        translator.update_partial("a long enough partial");
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert_eq!(events.lock().unwrap().len(), 1);
    }

    #[tokio::test]
    async fn history_is_trimmed_all_at_once() {
        let history: Vec<HistoryItem> = (0..MAX_HISTORY_SEGMENTS - 1).map(|i| HistoryItem::new(format!("s{i}"), format!("t{i}"))).collect();
        let (service, translator, _) = setup(FakeService::default(), history);
        translator.submit(Uuid::new_v4(), "last");
        translator.finish().await;
        translator.submit(Uuid::new_v4(), "after");
        translator.finish().await;
        let requests = service.requests.lock().unwrap();
        assert_eq!(requests[1].1.len(), HISTORY_AFTER_TRIM);
        assert_eq!(requests[1].1.last().unwrap(), &HistoryItem::new("last", "[last]"));
    }
}
