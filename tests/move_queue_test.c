/* Проверка штатных C-планировщиков без UART и прошивки MCU. */
#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "stepcompress.c"
#ifdef SPLIT_SYNC
#include "steppersync.c"
#endif

enum { MOTORS = 2, MOVES = 600, TOTAL = MOTORS * MOVES, MAX_SLOTS = 1024 };
struct record {
    struct queue_message *msg;
    uint64_t release, earliest;
    int seen;
};
static struct record records[TOTAL];
static int order[TOTAL], sent;

void
serialqueue_send_batch(struct serialqueue *sq, struct command_queue *cq,
                       struct list_head *msgs)
{
    while (!list_empty(msgs)) {
        struct queue_message *qm = list_first_entry(msgs, struct queue_message, node);
        list_del(&qm->node);
        int i;
        for (i = 0; i < TOTAL && records[i].msg != qm; i++)
            ;
        assert(i < TOTAL && !records[i].seen && sent < TOTAL);
        assert(qm->req_clock == records[i].release);
        records[i].earliest = qm->min_clock;
        records[i].seen = 1;
        order[sent++] = i;
    }
}

/* Независимая модель пула: активный шаговый блок уже не занимает слот.
 * Освобождение в тот же такт происходит до очередного приёма.
 * Передача мгновенная; задержки UART, MCU и GPIO здесь не моделируются. */
static int
pool_peak(int capacity, int ignore_pacing)
{
    uint64_t occupied[MAX_SLOTS], now = 0;
    int count = 0, peak = 0;
    for (int i = 0; i < sent; i++) {
        struct record *r = &records[order[i]];
        if (!ignore_pacing && now < r->earliest)
            now = r->earliest;
        int n = 0;
        for (int j = 0; j < count; j++)
            if (occupied[j] > now)
                occupied[n++] = occupied[j];
        count = n;
        if (count == capacity)
            return -1;
        if (count + 1 > peak)
            peak = count + 1;
        if (r->release > now)
            occupied[count++] = r->release;
        if (!ignore_pacing)
            assert(now <= r->release);
    }
    return peak;
}

static void
run_case(int capacity, uint64_t start)
{
    uint64_t clocks[MAX_SLOTS] = {0};
    struct stepcompress *sc[MOTORS];
    struct steppersync ss = {
        .move_clocks = clocks, .num_move_clocks = capacity
    };
#ifdef SPLIT_SYNC
    struct syncemitter emitters[MOTORS] = {0};
    list_init(&ss.se_list);
    for (int m = 0; m < MOTORS; m++) {
        list_init(&emitters[m].msg_queue);
        list_add_tail(&emitters[m].ss_node, &ss.se_list);
        sc[m] = stepcompress_alloc(&emitters[m].msg_queue);
        emitters[m].sc = sc[m];
    }
#else
    ss.sc_list = sc;
    ss.sc_num = MOTORS;
    for (int m = 0; m < MOTORS; m++)
        sc[m] = stepcompress_alloc(m);
#endif
    sent = 0;
    memset(records, 0, sizeof(records));
    int zero = 0;
    for (int m = 0; m < MOTORS; m++) {
        sc[m]->last_step_clock = start;
        sc[m]->sdir = 1;
        sc[m]->queue_step_msgtag = 1;
        for (int i = 0; i < MOVES; i++) {
            struct step_move move = {.interval = 100, .count = 2, .add = 0};
            uint64_t previous = start + i * 200;
#ifdef SPLIT_SYNC
            add_move(sc[m], &move);
            struct list_head *queue = sc[m]->msg_queue;
#else
#ifdef ADD_MOVE_HAS_CLOCK
            add_move(sc[m], previous + 100, &move);
#else
            add_move(sc[m], &move);
#endif
            struct list_head *queue = &sc[m]->msg_queue;
#endif
            struct queue_message *qm = list_last_entry(queue, struct queue_message, node);
            records[m * MOVES + i] = (struct record){.msg = qm, .release = previous};
            zero += qm->min_clock == 0;
        }
    }

    /* Частичный flush и продолжение: проверяем, что очередь не теряется. */
#ifdef SPLIT_SYNC
    steppersync_flush(&ss, start + 2000);
#elif defined(FLUSH_HAS_HISTORY)
    assert(!steppersync_flush(&ss, start + 2000, 0));
#else
    assert(!steppersync_flush(&ss, start + 2000));
#endif
    assert(sent == 22);
#ifdef SPLIT_SYNC
    steppersync_flush(&ss, start + MOVES * 200);
#elif defined(FLUSH_HAS_HISTORY)
    assert(!steppersync_flush(&ss, start + MOVES * 200, 0));
#else
    assert(!steppersync_flush(&ss, start + MOVES * 200));
#endif
    assert(sent == TOTAL);
    int peak = pool_peak(capacity, 0);
    printf("capacity=%d start=%" PRIu64 " commands=%d zero_release_clock=%d model_peak=%d\n",
           capacity, start, sent, zero, peak);
    fflush(stdout);
    assert(peak > 0 && peak <= capacity);
    /* Отрицательный контроль: игнорирование pacing обязано переполнить пул. */
    assert(pool_peak(capacity, 1) == -1);

    for (int i = 0; i < TOTAL; i++)
        message_free(records[i].msg);
    for (int m = 0; m < MOTORS; m++)
        stepcompress_free(sc[m]);
}

int
main(void)
{
    const int capacities[] = {1, 32, 1024};
    for (unsigned i = 0; i < sizeof(capacities) / sizeof(capacities[0]); i++) {
        run_case(capacities[i], 0);
        run_case(capacities[i], 1000);
    }
    return 0;
}
