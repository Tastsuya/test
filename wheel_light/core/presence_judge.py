class PresenceJudge:
    def __init__(self, absence_timeout_s=120.0, face_grace_s=10.0):
        self.absence_timeout_s = absence_timeout_s
        self.face_grace_s = face_grace_s
        self.candidate_since = None
        self.absent_confirmed = False
        self.present = False

    def update(self, t, pir_high, last_face_t):
        if self.absent_confirmed:
            self.present = bool(pir_high)
            if self.present:
                self.absent_confirmed = False
            return self.present
        face_recent = last_face_t is not None and t - last_face_t < self.face_grace_s
        if pir_high:
            self.candidate_since = None
            self.present = True
            return True
        self.present = False
        if face_recent:
            self.candidate_since = None
        else:
            self.candidate_since = t if self.candidate_since is None else self.candidate_since
            self.absent_confirmed = t - self.candidate_since >= self.absence_timeout_s
        return self.present

    def reset(self):
        self.candidate_since = None
        self.absent_confirmed = self.present = False
