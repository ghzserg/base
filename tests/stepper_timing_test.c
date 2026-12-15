/* Проверка времён запланированных шагов CoreXY, не ISR или GPIO MCU. */
#include <assert.h>
#include <inttypes.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "stepcompress.c"
#include "itersolve.h"
#include "trapq.h"

struct stepper_kinematics *corexy_stepper_alloc(char type);

/* Частота условных часов: проверяем время, а не аппаратную частоту MCU. */
static const double freq = 100000000., length = 100., start = 1.;

/* Независимый расчёт времени пересечения полушага на трапеции. */
static double
crossing_time(double d, double v, double a)
{
    double ramp = v * v / (2. * a);
    double duration = length / v + v / a;
    if (d < ramp)
        return sqrt(2. * d / a);
    if (d > length - ramp)
        return duration - sqrt(2. * (length - d) / a);
    return v / a + (d - ramp) / v;
}

static void
append_leg(struct trapq *tq, double when, double x, double y,
           double dx, double dy, double v, double a)
{
    double ramp = v / a, cruise = (length / v - ramp) / 2.;
    /* Две команды без остановки на стыке, затем торможение. */
    trapq_append(tq, when, ramp, cruise, 0., x, y, 0.,
                 dx, dy, 0., 0., v, a);
    trapq_append(tq, when + ramp + cruise, 0., cruise, ramp,
                 x + dx * length / 2., y + dy * length / 2., 0.,
                 dx, dy, 0., v, v, a);
}

static void
run_motor(struct trapq *tq, char motor, double scale, double dist,
          double v, double a, double max_error)
{
    struct stepper_kinematics *sk = corexy_stepper_alloc(motor);
#ifdef SPLIT_SYNC
    struct list_head queue;
    list_init(&queue);
    struct stepcompress *sc = stepcompress_alloc(&queue);
    stepcompress_fill(sc, 1, (uint32_t)ceil(max_error * freq), 1, 2);
    itersolve_set_trapq(sk, tq, dist);
#else
    struct stepcompress *sc = stepcompress_alloc(1);
    stepcompress_fill(sc, (uint32_t)ceil(max_error * freq), 1, 2);
    itersolve_set_trapq(sk, tq);
    itersolve_set_stepcompress(sk, sc, dist);
#endif
    stepcompress_set_time(sc, 0., freq);
    itersolve_set_position(sk, 0., 0., 0.);
    double duration = length / v + v / a, back = start + duration + .05;
    double end = back + duration;
    /* Несколько частичных flush вместо одного общего прохода. */
    for (double t = start; t < end; t += .037) {
#ifdef SPLIT_SYNC
        assert(!itersolve_generate_steps(sk, sc, t));
#else
        assert(!itersolve_generate_steps(sk, t));
#endif
        assert(!stepcompress_flush(sc, (uint64_t)(t * freq)));
    }
#ifdef SPLIT_SYNC
    assert(!itersolve_generate_steps(sk, sc, end + .02));
#else
    assert(!itersolve_generate_steps(sk, end + .02));
#endif
    assert(!stepcompress_flush(sc, UINT64_MAX));
    int expected = (int)llround(length * fabs(scale) / dist);
    int limit = 2 * expected + 10;
    struct pull_history_steps *history = calloc(limit, sizeof(*history));
    assert(history);
    int n = stepcompress_extract_old(sc, history, limit, 0, UINT64_MAX);
    assert(n < limit);
    int64_t position = 0;
    int forward_count = 0, back_count = 0;
    uint64_t previous = 0, min_gap = UINT64_MAX;
    double worst_error = 0.;
    /* История выдаётся от новых блоков к старым; разворачиваем её. */
    for (int i = n - 1; i >= 0; --i) {
        struct pull_history_steps *h = &history[i];
        assert(h->start_position == position);
        int sign = h->step_count > 0 ? 1 : -1;
        uint64_t tick = h->first_clock;
        int64_t interval = h->interval;
        for (int j = 0; j < abs(h->step_count); ++j) {
            assert(tick > previous);
            if (previous && tick - previous < min_gap)
                min_gap = tick - previous;
            previous = tick;
            double actual = tick / freq;
            int returning = actual > start + duration + .025;
            assert(scale != 0.);
            assert(sign == ((scale > 0.) != returning ? 1 : -1));
            /* Координата границы шага, независимо от сжатия queue_step. */
            double d = (position + .5 * sign) * dist / scale;
            if (returning)
                d = length - d;
            assert(d >= 0. && d <= length);
            double ideal = (returning ? back : start) + crossing_time(d, v, a);
            double error = fabs(actual - ideal);
            if (error > worst_error)
                worst_error = error;
            if (error > max_error + .000002) {
                fprintf(stderr, "motor=%c v=%.0f a=%.0f step=%" PRId64
                        " actual=%.9f ideal=%.9f error=%.3f us\n",
                        motor, v, a, position, actual, ideal, error * 1e6);
                abort();
            }
            position += sign;
            if (returning)
                back_count++;
            else
                forward_count++;
            if (j + 1 < abs(h->step_count)) {
                interval += h->add;
                assert(interval > 0);
                tick += interval;
            }
        }
        assert(tick == h->last_clock);
    }
    printf("motor=%c scale=%+.6f v=%.0f a=%.0f steps=%d/%d expected=%d "
           "min_gap_us=%.3f max_error_us=%.3f\n", motor, scale, v, a,
           forward_count, back_count, expected,
           min_gap == UINT64_MAX ? 0. : min_gap / freq * 1e6,
           worst_error * 1e6);
    fflush(stdout);
    assert(forward_count == expected && back_count == expected);
    assert(position == 0 && stepcompress_find_past_position(sc, UINT64_MAX) == 0);
    free(history);
    stepcompress_free(sc);
#ifdef SPLIT_SYNC
    message_queue_free(&queue);
#endif
    free(sk);
}

int
main(int argc, char **argv)
{
    assert(argc == 4);
    double distances[] = {atof(argv[1]), atof(argv[2])};
    double max_error = atof(argv[3]), diagonal = sqrt(.5);
    assert(distances[0] > 0. && distances[1] > 0. && max_error > 0.);
    const double axes[][2] = {{1., 0.}, {0., 1.},
                              {diagonal, diagonal}, {diagonal, -diagonal}};
    for (int v = 500; v <= 600; v += 100) {
        for (int a = 20000; a <= 30000; a += 10000) {
            for (unsigned i = 0; i < sizeof(axes) / sizeof(axes[0]); ++i) {
                double x = axes[i][0], y = axes[i][1];
                struct trapq *tq = trapq_alloc();
                double duration = length / v + (double)v / a;
                append_leg(tq, start, 0., 0., x, y, v, a);
                append_leg(tq, start + duration + .05, x * length,
                           y * length, -x, -y, v, a);
                printf("axis=(%+.6f,%+.6f)\n", x, y);
                run_motor(tq, '+', x + y, distances[0], v, a, max_error);
                run_motor(tq, '-', x - y, distances[1], v, a, max_error);
                trapq_free(tq);
            }
        }
    }
    return 0;
}
