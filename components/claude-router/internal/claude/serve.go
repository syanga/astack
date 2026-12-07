package claude

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/api/handlers"
	claudehandlers "github.com/router-for-me/CLIProxyAPI/v8/sdk/api/handlers/claude"
	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"

	"github.com/syanga/astack/components/claude-router/internal/router"
)

const (
	maxRequestBody         = 64 << 20
	maxRoutingSteps        = 8
	unknownResetRetryAfter = 5 * time.Minute
	maxEventModelLen       = 128
)

func eventModel(model string) string {
	if len(model) <= maxEventModelLen {
		return model
	}
	cut := maxEventModelLen
	for cut > 0 && (model[cut]&0xc0) == 0x80 {
		cut--
	}
	return model[:cut]
}

func (s *Service) handler() http.Handler {
	e := gin.New()
	e.Use(gin.CustomRecoveryWithWriter(io.Discard, func(c *gin.Context, _ any) {
		writeError(c, http.StatusInternalServerError, "api_error", "claude-router: internal error")
	}))
	e.Use(preconnect, s.authenticate, s.recoverStore)
	e.POST("/v1/messages", s.messages)
	e.GET("/claude-router/status", s.status)
	e.POST("/claude-router/move", s.move)
	e.NoRoute(func(c *gin.Context) {
		writeError(c, http.StatusNotFound, "not_found_error", "claude-router serves POST /v1/messages only")
	})
	return e
}

// preconnect answers Claude Code's startup probe, a HEAD /api/hello sent to
// ANTHROPIC_BASE_URL without credentials, before authentication. It makes no
// upstream call and records no event. Any other request without the client
// token is still rejected.
func preconnect(c *gin.Context) {
	if c.Request.Method == http.MethodHead && c.Request.URL.Path == "/api/hello" {
		c.Status(http.StatusOK)
		c.Abort()
	}
}

// authenticate accepts the private client token as x-api-key or as a bearer
// token, then removes both headers so the SDK never sees the client token.
func (s *Service) authenticate(c *gin.Context) {
	got := c.GetHeader("X-Api-Key")
	if got == "" {
		if v, ok := strings.CutPrefix(c.GetHeader("Authorization"), "Bearer "); ok {
			got = strings.TrimSpace(v)
		}
	}
	if subtle.ConstantTimeCompare([]byte(got), []byte(s.token)) != 1 {
		s.events.emit(Event{Kind: "client_auth_rejected", Status: http.StatusUnauthorized})
		writeError(c, http.StatusUnauthorized, "authentication_error", "claude-router: invalid client token")
		c.Abort()
		return
	}
	c.Request.Header.Del("X-Api-Key")
	c.Request.Header.Del("Authorization")
	c.Next()
}

func (s *Service) recoverStore(c *gin.Context) {
	_ = s.router.Recover()
	c.Next()
}

func writeError(c *gin.Context, status int, kind, message string) {
	writeErrorRetry(c, status, kind, message, false)
}

func describeStoreError(err error) (message string, recoverable bool) {
	message = "claude-router: " + err.Error()
	if errors.Is(err, router.ErrFailed) && !errors.Is(err, router.ErrLockReplaced) {
		return message + "; the router retries it on a later request", true
	}
	return message, false
}

func writeStoreError(c *gin.Context, err error) {
	message, recoverable := describeStoreError(err)
	if recoverable {
		c.Header("Retry-After", journalRetryAfterSeconds)
	}
	writeErrorRetry(c, http.StatusServiceUnavailable, "api_error", message, recoverable)
}

var journalRetryAfterSeconds = strconv.Itoa(int(router.RecoverEvery / time.Second))

// Claude Code 2.1.300 and Agent SDK 0.3.300 retry a 503 with their own
// backoff unless x-should-retry is false, and honor retry-after.
func answerRetriesSpent(c *gin.Context, last router.Class, message string) {
	retry := last == router.ClassNetwork
	if retry {
		c.Header("Retry-After", networkRetryAfterSeconds)
	}
	writeErrorRetry(c, http.StatusServiceUnavailable, "api_error", message, retry)
}

const networkRetryAfterSeconds = "5"

const capMessage = "claude-router: request reached the router's upstream attempt cap"

func writeErrorRetry(c *gin.Context, status int, kind, message string, retry bool) {
	c.Header("X-Should-Retry", strconv.FormatBool(retry))
	c.Header("Content-Type", "application/json")
	body, _ := json.Marshal(map[string]any{"type": "error", "error": map[string]string{"type": kind, "message": message}})
	c.Data(status, "application/json", body)
}

func errorType(status int) string {
	switch {
	case status == http.StatusTooManyRequests:
		return "rate_limit_error"
	case status == 529:
		return "overloaded_error"
	case status >= 500:
		return "api_error"
	case status == http.StatusNotFound:
		return "not_found_error"
	case status == http.StatusRequestEntityTooLarge:
		return "request_too_large"
	}
	return "invalid_request_error"
}

type outcome struct {
	Delivered    bool
	ClientGone   bool
	Violation    string
	Refused      refusal
	ServedFailed bool
	Status       int
	Err          error
	Class        router.Class
	Phase        phase
	Message      string
	Header       http.Header
	AttemptAt    time.Time
	Attempts     int
	Result       string
	Usage        Usage
	Quota        *UsageReading
}

func (s *Service) messages(c *gin.Context) {
	start := s.now()
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, maxRequestBody+1))
	if err != nil {
		writeError(c, http.StatusBadRequest, "invalid_request_error", "claude-router: could not read the request body")
		return
	}
	if len(body) > maxRequestBody {
		writeError(c, http.StatusRequestEntityTooLarge, "request_too_large", "claude-router: request body too large")
		return
	}
	id, err := ResolveIdentity(c.Request.Header, body)
	if err != nil {
		s.events.emit(Event{Kind: "request_rejected", Decision: router.Reject, Reason: string(router.ReasonMissingIdentity), Status: http.StatusBadRequest})
		writeError(c, http.StatusBadRequest, "invalid_request_error", err.Error())
		return
	}
	conv := ConversationHash(id.Conversation)
	stream := id.Stream
	req := router.Request{Conversation: id.Conversation, Agent: id.Agent, ParentAgent: id.ParentAgent, Model: id.Model, Attempt: 1}
	call := fmt.Sprintf("r%d", s.seq.Add(1))
	spend := &budget{}
	upstream := 0
	rechecked := map[router.AccountID]bool{}
	var tried router.AccountID
	model := eventModel(id.Model)
	finish := func(kind string, account router.AccountID, d router.Decision, status int, out *outcome) {
		dur := s.now().Sub(start).Milliseconds()
		e := Event{Kind: kind, Conversation: conv, Account: account, Model: model, Decision: d.Kind, Reason: string(d.Reason), Status: status, Attempt: req.Attempt, Attempts: upstream, Stream: &stream, DurationMS: &dur}
		if d.Kind == router.Wait {
			e.Until = d.Until
		}
		if out != nil {
			e.Outcome, e.Class, e.Quota, e.AttemptStart = out.Result, out.Class, out.Quota, out.AttemptAt
			if out.Usage.known() {
				u := out.Usage
				e.Usage = &u
			}
		}
		s.events.emit(e)
	}

	s.overage.catchUp(c.Request.Context())
	for step := 0; step < maxRoutingSteps; step++ {
		at := s.clock.instant()
		now := at.Stamp
		d, err := s.router.Route(at, req)
		if err != nil {
			finish("request", "", router.Decision{}, http.StatusServiceUnavailable, nil)
			writeStoreError(c, err)
			return
		}
		if d.RecheckOverage && s.recheckOverage(c.Request.Context(), d.Account, rechecked) {
			continue
		}
		account := d.Account
		switch d.Kind {
		case router.Place, router.Dispatch, router.Retry:
		case router.Migrate:
			s.events.emit(Event{Kind: "migrated", Conversation: conv, Account: d.Account, From: d.From, Reason: string(d.Reason)})
		case router.Refuse:
			finish("request", d.Account, d, http.StatusServiceUnavailable, nil)
			writeError(c, http.StatusServiceUnavailable, "api_error", s.refuseMessage(d))
			return
		case router.Wait:
			s.answerWait(c, at.Wall, d.Until, d.ResetKnown, "claude-router: no account can serve this model now")
			finish("request", "", d, http.StatusTooManyRequests, nil)
			return
		case router.Reauth, router.Unavailable:
			finish("request", d.Account, d, http.StatusServiceUnavailable, nil)
			writeError(c, http.StatusServiceUnavailable, "api_error", loginMessage(d))
			return
		case router.Reject:
			finish("request", "", d, http.StatusBadRequest, nil)
			writeError(c, http.StatusBadRequest, "invalid_request_error", "claude-router: request has no conversation identity")
			return
		case router.Fail:
			finish("request", d.Account, d, http.StatusServiceUnavailable, nil)
			answerRetriesSpent(c, req.LastFailure, "claude-router: request failed after the router's retry budget")
			return
		}

		if spend.spent() >= s.transport.limit {
			// The conversation moved since this request's last attempt, by
			// this request's migration or a concurrent one: the client sends
			// again, and its resend goes to the new account.
			if account != tried {
				s.answerWait(c, now, now.Add(time.Second), true, fmt.Sprintf("claude-router: this conversation moved from %s to %s; send the request again", tried, account))
				finish("request", account, d, http.StatusTooManyRequests, nil)
				return
			}
			finish("request", account, router.Decision{Kind: router.Fail, Reason: router.ReasonRetryBudget}, http.StatusServiceUnavailable, nil)
			answerRetriesSpent(c, req.LastFailure, capMessage)
			return
		}
		tried = account
		authID := s.authIDs[account]
		info := callInfo{id: fmt.Sprintf("%s-%d", call, step), account: account, model: id.Model, conversation: conv, userAgent: c.GetHeader("User-Agent"), attempt: req.Attempt, budget: spend}
		out := s.dispatch(c, info, authID, id, body)
		upstream += out.Attempts
		switch {
		case out.ClientGone:
			finish("request", account, d, 499, &out)
			return
		case out.Delivered:
			finish("request", account, d, http.StatusOK, &out)
			return
		case out.Violation != "":
			s.events.emit(Event{Kind: "pin_violation", Conversation: conv, Account: account, Detail: out.Violation})
			finish("request", account, d, http.StatusBadGateway, &out)
			writeError(c, http.StatusBadGateway, "api_error", "claude-router: "+out.Violation)
			return
		case out.ServedFailed:
			finish("request", account, d, http.StatusServiceUnavailable, &out)
			writeStoreError(c, out.Err)
			return
		}
		if r, ok := out.Refused.(ineligible); ok {
			s.events.emit(Event{Kind: "attempt_refused", Conversation: conv, Account: account, Reason: string(r.reason)})
			continue
		}
		if spend.spent() > s.transport.limit {
			finish("request", account, router.Decision{Kind: router.Fail, Reason: router.ReasonRetryBudget}, http.StatusServiceUnavailable, &out)
			answerRetriesSpent(c, out.Class, capMessage)
			return
		}
		if out.Phase == beforeWrite {
			finish("request", account, router.Decision{Kind: router.Fail, Reason: router.ReasonUnreachable}, http.StatusServiceUnavailable, &out)
			answerRetriesSpent(c, out.Class, fmt.Sprintf("claude-router: the provider could not be reached for %s (last error: %v)", s.transport.netRetryFor, out.Err))
			return
		}
		if out.Attempts == 0 {
			finish("request", account, d, http.StatusServiceUnavailable, &out)
			writeError(c, http.StatusServiceUnavailable, "api_error", "claude-router: the SDK refused the pinned account without an upstream attempt")
			return
		}
		attemptAt, _, _ := s.bounded(out.AttemptAt, out.AttemptAt, true)
		class := s.router.Report(router.Failure{
			Account:      account,
			Model:        id.Model,
			Class:        out.Class,
			AttemptStart: attemptAt,
			Observation:  exhaustionEvidence(out.Header, attemptAt, out.Class),
		})
		if class != router.ClassNetwork {
			s.events.emit(Event{Kind: "attempt_failed", Conversation: conv, Account: account, Model: model, Class: class, Status: out.Status, Attempt: req.Attempt, AttemptStart: out.AttemptAt, Quota: out.Quota})
		}
		if class == router.ClassRequestScoped {
			status := out.Status
			if status < 400 || status >= 500 {
				status = http.StatusBadGateway
			}
			finish("request", account, router.Decision{Kind: router.Fail, Reason: router.ReasonRequestScoped}, status, &out)
			writeError(c, status, errorType(status), upstreamMessage(out.Message))
			return
		}
		req.LastFailure = class
		req.Attempt++
		if class == router.ClassTransient || class == router.ClassNetwork || class == router.ClassThrottle {
			if !sleepCtx(c.Request.Context(), retryBackoff(req.Attempt)) {
				return
			}
		}
	}
	finish("request", "", router.Decision{Kind: router.Fail, Reason: router.ReasonRetryBudget}, http.StatusServiceUnavailable, nil)
	writeError(c, http.StatusServiceUnavailable, "api_error", "claude-router: request could not be routed")
}

func upstreamMessage(text string) string {
	var e struct {
		Error struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if json.Unmarshal([]byte(text), &e) == nil && e.Error.Message != "" {
		return e.Error.Message
	}
	return text
}

func retryBackoff(attempt int) time.Duration {
	d := 250 * time.Millisecond << max(0, attempt-2)
	return min(d, 2*time.Second)
}

func sleepCtx(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}

// recheckOverage reads the setting of the account a decision relied on, or
// of every account when the decision names none, once per client request
// each. It reports whether it read any.
func (s *Service) recheckOverage(ctx context.Context, account router.AccountID, done map[router.AccountID]bool) bool {
	targets := []router.AccountID{account}
	if account == "" {
		targets = targets[:0]
		for _, a := range s.cfg.Accounts {
			targets = append(targets, a.ID)
		}
	}
	read := false
	for _, a := range targets {
		if !done[a] {
			done[a], read = true, true
			s.overage.recheck(ctx, a)
		}
	}
	return read
}

// refuseMessage names the account and the reason. For an unknown reading it
// also names each failed settings read, because a revoked login shows up
// only there: the read fails and the reading stays unknown.
func (s *Service) refuseMessage(d router.Decision) string {
	switch d.Reason {
	case router.ReasonPaidUse:
		return fmt.Sprintf("claude-router: account %s reported paid use, and no other account can take this conversation; the router does not send it more requests", d.Account)
	case router.ReasonOverageEnabled:
		return fmt.Sprintf("claude-router: account %s has paid overflow enabled; the router serves included allowance only", d.Account)
	}
	msg := "claude-router: no account has a fresh reading that paid overflow is disabled"
	accounts := make([]router.AccountID, 0, len(s.cfg.Accounts))
	for _, a := range s.cfg.Accounts {
		accounts = append(accounts, a.ID)
	}
	if d.Reason != router.ReasonNoVerified {
		msg = fmt.Sprintf("claude-router: account %s has no fresh reading that paid overflow is disabled (%s)", d.Account, d.Reason)
		accounts = []router.AccountID{d.Account}
	}
	for _, a := range accounts {
		if f := s.overage.readFailure(a); f != "" {
			msg += fmt.Sprintf("; the last settings read for %s failed (%s), and if its login was revoked, run claude-router stop, claude-router login -account %s -no-browser, then claude-router start", a, f, a)
		}
	}
	return msg
}

func loginMessage(d router.Decision) string {
	if d.Kind == router.Unavailable {
		return "claude-router: no enrolled account is logged in; run claude-router stop, claude-router login -account NAME -no-browser for each account, then claude-router start"
	}
	return fmt.Sprintf("claude-router: account %s needs a new proxy login; run claude-router stop, claude-router login -account %s -no-browser, then claude-router start", d.Account, d.Account)
}

// answerWait is the local 429 clients wait through: unified status rejected,
// the reset, and retry-after for the same delay. An unknown reset omits the
// reset header and sends a bounded retry-after. It never uses spend-cap
// error shapes.
func (s *Service) answerWait(c *gin.Context, now, until time.Time, known bool, prefix string) {
	c.Header("Anthropic-Ratelimit-Unified-Status", "rejected")
	delay := unknownResetRetryAfter
	msg := prefix + "; the reset time is unknown"
	if known && until.After(now) {
		delay = until.Sub(now)
		c.Header("Anthropic-Ratelimit-Unified-Reset", strconv.FormatInt(until.Unix(), 10))
		msg = fmt.Sprintf("%s; usable again at %s", prefix, until.UTC().Format(time.RFC3339))
	}
	secs := int64((delay + time.Second - 1) / time.Second)
	c.Header("Retry-After", strconv.FormatInt(secs, 10))
	body, _ := json.Marshal(map[string]any{"type": "error", "error": map[string]string{"type": "rate_limit_error", "message": msg}})
	c.Data(http.StatusTooManyRequests, "application/json", body)
}

func (s *Service) dispatch(c *gin.Context, info callInfo, authID string, id Identity, body []byte) outcome {
	call, account := info.id, info.account
	api := claudehandlers.NewClaudeCodeAPIHandler(s.base)
	ctx, cancel := s.base.GetContextWithCancel(api, c, context.Background())
	ctx = handlers.WithPinnedAuthID(ctx, authID)
	ctx = withCall(ctx, info)
	defer s.transport.forget(call)
	var out outcome
	if id.Stream {
		out = s.relayStream(c, ctx, call, account, id, body)
	} else {
		out = s.relayMessage(c, ctx, call, account, id, body)
	}
	cancel(out.Err)
	if !out.Delivered && c.Request.Context().Err() != nil {
		out = outcome{ClientGone: true, Result: "client_canceled"}
	}
	var tried []attempt
	for _, a := range s.transport.attempts(call) {
		if a.Refused == nil {
			tried = append(tried, a)
			if a.Phase != beforeWrite {
				out.Attempts++
			}
			continue
		}
		out.Refused = a.Refused
		if _, ok := a.Refused.(offPin); ok && out.Violation == "" {
			out.Violation = "the SDK attempted another account than the pinned one"
		}
	}
	if n := len(tried); n > 0 {
		last := tried[n-1]
		out.AttemptAt = tried[0].Start
		for i := n - 1; i >= 0; i-- {
			if q := quotaFrom(tried[i].Header, tried[i].End); q != nil {
				out.Quota = q
				break
			}
		}
		if !out.Delivered && !out.ClientGone {
			out.AttemptAt = last.Start
			if out.Header == nil {
				out.Header = last.Header
			}
			if last.Phase != "" {
				out.Class, out.Phase, out.Err, out.Status = router.ClassNetwork, last.Phase, last.Err, 0
			}
			if out.Class == "" {
				out.Class = classify(last.Status, out.Status, out.Err, last.Header)
			}
		}
	}
	return out
}

func (s *Service) networkFailed(info callInfo, a attempt) {
	detail := a.Err.Error()
	if len(detail) > 200 {
		detail = detail[:200]
	}
	s.events.emit(Event{Kind: "attempt_failed", Conversation: info.conversation, Account: a.Account, Class: router.ClassNetwork, Phase: string(a.Phase), Attempt: info.attempt, Detail: detail})
}

// attemptsObserved reports why a response must not reach the client: the
// router's transport saw no upstream attempt for the call, or saw one for
// another account. Either means the SDK sent the request around the
// router's attempt record and paid-use observation.
func (s *Service) attemptsObserved(call string, account router.AccountID) string {
	sent := 0
	for _, a := range s.transport.attempts(call) {
		if a.Account != account {
			return "the SDK attempted another account than the pinned one"
		}
		if a.Refused == nil {
			sent++
		}
	}
	if sent == 0 {
		return "the router's transport observed no upstream attempt for this response"
	}
	return ""
}

func failureOf(status int, err error) outcome {
	if status == 0 {
		status = http.StatusBadGateway
	}
	msg := http.StatusText(status)
	if err != nil {
		msg = err.Error()
	}
	var terminated *cliproxyexecutor.RequestTerminatedError
	if errors.As(err, &terminated) && len(terminated.Body) > 0 {
		msg = string(terminated.Body)
	}
	return outcome{Status: status, Err: err, Message: msg, Result: "failed_before_output"}
}

func (s *Service) relayMessage(c *gin.Context, ctx context.Context, call string, account router.AccountID, id Identity, body []byte) outcome {
	resp, _, errMsg := s.base.ExecuteWithAuthManager(ctx, "claude", id.Model, body, "")
	if c.Request.Context().Err() != nil {
		return outcome{ClientGone: true, Result: "client_canceled"}
	}
	if errMsg != nil {
		return failureOf(errMsg.StatusCode, errMsg.Error)
	}
	if v := s.attemptsObserved(call, account); v != "" {
		return outcome{Violation: v, Result: "pin_violation"}
	}
	if err := s.markServed(id.Conversation, account); err != nil {
		return outcome{ServedFailed: true, Err: err, Result: "served_mark_failed"}
	}
	out := outcome{Delivered: true, Result: "completed"}
	if u, ok := usageFrom("message", resp); ok {
		out.Usage = u
	}
	c.Data(http.StatusOK, "application/json", resp)
	return out
}

// relayStream holds the response until the first complete SSE event. An
// error event before any output is a failure the router may retry; any
// other first event commits the response. After that, the router relays
// every chunk, marks the assignment served at the first completed content
// block before the chunk that completes it reaches the client, and ends the
// stream gracefully whatever happens upstream.
func (s *Service) relayStream(c *gin.Context, ctx context.Context, call string, account router.AccountID, id Identity, body []byte) outcome {
	data, _, errs := s.base.ExecuteStreamWithAuthManager(ctx, "claude", id.Model, body, "")
	var scan sseScanner
	var pending []byte
	committed, served, stopped := false, false, false
	out := outcome{}
	handle := func(events []sseEvent) error {
		for _, ev := range events {
			switch ev.Name {
			case "message_start", "message_delta":
				if u, ok := usageFrom(ev.Name, ev.Data); ok {
					out.Usage.merge(u)
				}
			case "content_block_stop", "message_stop":
				stopped = stopped || ev.Name == "message_stop"
				if !served {
					served = true
					if err := s.markServed(id.Conversation, account); err != nil {
						return err
					}
				}
			case "error":
				out.Result = "error_after_output"
			}
		}
		return nil
	}
	streamError := func(kind, message string) {
		payload, _ := json.Marshal(map[string]any{"type": "error", "error": map[string]string{"type": kind, "message": message}})
		_, _ = fmt.Fprintf(c.Writer, "event: error\ndata: %s\n\n", payload)
		c.Writer.Flush()
	}
	commit := func() {
		committed = true
		out.Delivered = true
		c.Header("Content-Type", "text/event-stream")
		c.Header("Cache-Control", "no-cache")
		c.Status(http.StatusOK)
		_, _ = c.Writer.Write(pending)
		c.Writer.Flush()
		pending = nil
	}
	for data != nil || errs != nil {
		select {
		case <-c.Request.Context().Done():
			out.ClientGone, out.Delivered, out.Result = true, false, "client_canceled"
			return out
		case msg, ok := <-errs:
			if !ok {
				errs = nil
				continue
			}
			if !committed {
				f := failureOf(msg.StatusCode, msg.Error)
				return f
			}
			streamError(errorType(msg.StatusCode), "upstream stream failed")
			out.Result = "error_after_output"
			return out
		case chunk, ok := <-data:
			if !ok {
				data = nil
				continue
			}
			events := scan.feed(chunk)
			if !committed {
				pending = append(pending, chunk...)
				if len(events) == 0 {
					continue
				}
				if events[0].Name == "error" {
					kind := streamErrorType(events[0].Data)
					f := failureOf(529, errors.New("in-stream "+kind+" before output"))
					f.Class = classifyStreamError(kind)
					return f
				}
				if v := s.attemptsObserved(call, account); v != "" {
					return outcome{Violation: v, Result: "pin_violation"}
				}
				if err := handle(events); err != nil {
					return outcome{ServedFailed: true, Err: err, Result: "served_mark_failed"}
				}
				commit()
			} else {
				if err := handle(events); err != nil {
					message, _ := describeStoreError(err)
					streamError("api_error", message)
					out.Result = "served_mark_failed"
					return out
				}
				_, _ = c.Writer.Write(chunk)
				c.Writer.Flush()
			}
		}
	}
	if !committed {
		f := failureOf(http.StatusBadGateway, errors.New("upstream stream ended before any event"))
		f.Class = router.ClassTransient
		return f
	}
	if out.Result == "" {
		out.Result = "completed"
		if !stopped {
			out.Result = "incomplete"
			streamError("api_error", "upstream stream ended before message_stop")
		}
	}
	return out
}

func (s *Service) markServed(conv router.ConversationID, account router.AccountID) error {
	if err := s.router.Served(s.now(), conv, account); err != nil {
		s.events.emit(Event{Kind: "served_mark_failed", Conversation: ConversationHash(conv), Account: account})
		return err
	}
	s.events.emit(Event{Kind: "served", Conversation: ConversationHash(conv), Account: account})
	return nil
}

// AccountStatus is one enrolled account in the status output. NeedsLogin,
// NeedsLoginAt, and Rejections are the router's durable account state.
// Quota is the newest quota observation, kept only in memory; its At is the
// time the response that carried it arrived. Bound counts the account's
// assigned conversations, and Active those with a request or assignment
// within ActiveFor.
type AccountStatus struct {
	ID           router.AccountID   `json:"id"`
	Registered   bool               `json:"registered"`
	Overage      overageState       `json:"overage"`
	NeedsLogin   bool               `json:"needs_login"`
	NeedsLoginAt time.Time          `json:"needs_login_at,omitzero"`
	Rejections   []router.Rejection `json:"rejections,omitempty"`
	Capacity     float64            `json:"capacity"`
	Quota        router.Observation `json:"quota"`
	Bound        int                `json:"bound"`
	Active       int                `json:"active"`
	Usage        UsageReading       `json:"usage,omitzero"`
	Resets       ResetsReading      `json:"resets,omitzero"`
}

// BindingStatus is one assigned conversation. Conversation is the first 12
// hex digits of the SHA-256 of the session ID, as in events. LastRequest is
// zero when the conversation has had no request since the service started.
type BindingStatus struct {
	Conversation string           `json:"conversation"`
	Account      router.AccountID `json:"account"`
	Reason       router.Reason    `json:"reason"`
	Since        time.Time        `json:"since"`
	Served       bool             `json:"served"`
	LastRequest  time.Time        `json:"last_request,omitzero"`
	Active       bool             `json:"active"`
}

// Status is the status output. It holds no token, prompt, or header value.
// Journal is "ok", or the error that stopped the assignment journal, which
// names its latest cause. JournalFailure is set while the journal is failed.
type Status struct {
	Listen          string          `json:"listen"`
	Accounts        []AccountStatus `json:"accounts"`
	Conversations   int             `json:"conversations"`
	Bindings        []BindingStatus `json:"bindings"`
	Now             time.Time       `json:"now"`
	Started         time.Time       `json:"started"`
	PID             int             `json:"pid"`
	Journal         string          `json:"journal"`
	Binary          string          `json:"binary"`
	BinarySHA256    string          `json:"binary_sha256"`
	CodeSHA256      string          `json:"code_sha256"`
	SDK             string          `json:"sdk"`
	QuotaFreshFor   Duration        `json:"quota_fresh_for"`
	OverageFreshFor Duration        `json:"overage_fresh_for"`
	ActiveFor       Duration        `json:"active_for"`

	JournalFailure *router.JournalFailure `json:"journal_failure,omitempty"`
}

// Status returns the service status.
func (s *Service) Status() Status {
	now := s.now()
	cfg := s.router.Config()
	ov := s.overage.snapshot()
	usage, resets := s.overage.usageSnapshot()
	last := s.router.LastRequests()
	st := Status{Listen: s.addr, Now: now, Started: s.started, PID: os.Getpid(), Journal: "ok",
		Binary: buildRevision, BinarySHA256: s.digest, CodeSHA256: codeDigest(), SDK: sdkVersion, QuotaFreshFor: Duration(cfg.FreshFor), OverageFreshFor: s.cfg.OverageFreshFor, ActiveFor: Duration(cfg.ActiveFor)}
	bindings, err := s.store.Bindings()
	if err != nil {
		st.Journal = err.Error()
		st.JournalFailure = s.store.JournalFailure()
	}
	st.Conversations = len(bindings)
	horizon := now.Add(-cfg.ActiveFor)
	bound, active := map[router.AccountID]int{}, map[router.AccountID]int{}
	for conv, b := range bindings {
		seen := last[conv]
		latest := seen
		if b.Since.After(latest) {
			latest = b.Since
		}
		on := !latest.Before(horizon)
		bound[b.Account]++
		if on {
			active[b.Account]++
		}
		st.Bindings = append(st.Bindings, BindingStatus{Conversation: ConversationHash(conv), Account: b.Account,
			Reason: b.Reason, Since: b.Since, Served: b.Served, LastRequest: seen, Active: on})
	}
	sort.Slice(st.Bindings, func(i, j int) bool {
		if !st.Bindings[i].Since.Equal(st.Bindings[j].Since) {
			return st.Bindings[i].Since.After(st.Bindings[j].Since)
		}
		return st.Bindings[i].Conversation < st.Bindings[j].Conversation
	})
	for _, a := range s.router.Accounts() {
		st.Accounts = append(st.Accounts, AccountStatus{ID: a.ID, Registered: s.authIDs[a.ID] != "", Overage: ov[a.ID],
			NeedsLogin: a.NeedsLogin, NeedsLoginAt: a.NeedsLoginAt, Rejections: a.Rejections, Capacity: a.Capacity,
			Quota: a.Observation, Bound: bound[a.ID], Active: active[a.ID], Usage: usage[a.ID], Resets: resets[a.ID]})
	}
	return st
}

func (s *Service) move(c *gin.Context) {
	var m struct {
		Conversation string `json:"conversation"`
		To           string `json:"to"`
	}
	body, _ := io.ReadAll(io.LimitReader(c.Request.Body, 1<<16))
	if json.Unmarshal(body, &m) != nil || m.Conversation == "" || m.To == "" {
		writeError(c, http.StatusBadRequest, "invalid_request_error", `claude-router: move takes {"conversation": SESSION_ID or HASH, "to": ACCOUNT}`)
		return
	}
	conv, matches, err := s.resolveConversation(m.Conversation)
	switch {
	case errors.Is(err, router.ErrFailed):
		writeStoreError(c, err)
		return
	case matches > 1:
		writeError(c, http.StatusConflict, "invalid_request_error", fmt.Sprintf("claude-router: %s matches %d conversations; give more of the hash", m.Conversation, matches))
		return
	}
	to := router.AccountID(m.To)
	from, err := s.router.MoveFrom(s.now(), conv, to)
	switch {
	case errors.Is(err, router.ErrUnassigned):
		writeError(c, http.StatusNotFound, "not_found_error", "claude-router: the conversation has no assignment")
		return
	case errors.Is(err, router.ErrFailed):
		writeStoreError(c, err)
		return
	case err != nil:
		writeError(c, http.StatusBadRequest, "invalid_request_error", "claude-router: "+err.Error())
		return
	}
	hash := ConversationHash(conv)
	if from != to {
		s.events.emit(Event{Kind: "migrated", Conversation: hash, Account: to, From: from, Reason: string(router.ReasonManual)})
	}
	c.JSON(http.StatusOK, map[string]string{"conversation": hash, "from": string(from), "account": string(to)})
}

func (s *Service) resolveConversation(ref string) (router.ConversationID, int, error) {
	if _, ok, err := s.router.Lookup(router.ConversationID(ref)); ok || err != nil {
		return router.ConversationID(ref), 1, err
	}
	if !hashPrefix.MatchString(ref) {
		return router.ConversationID(ref), 0, nil
	}
	bindings, err := s.store.Bindings()
	if err != nil {
		return "", 0, err
	}
	var found router.ConversationID
	matches := 0
	for conv := range bindings {
		sum := sha256.Sum256([]byte(conv))
		if strings.HasPrefix(hex.EncodeToString(sum[:]), ref) {
			found = conv
			matches++
		}
	}
	if matches == 0 {
		return router.ConversationID(ref), 0, nil
	}
	return found, matches, nil
}

var hashPrefix = regexp.MustCompile(`^[0-9a-f]{4,64}$`)

func (s *Service) status(c *gin.Context) {
	c.JSON(http.StatusOK, s.Status())
}
