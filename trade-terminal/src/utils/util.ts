let userId = '';

export const updateDetails = {
  getUserId: () => userId,
  setUserId: (id: string) => { userId = id; },
  getUniqID: () => {
    const stored = localStorage.getItem('USER_DATA');
    let uid = userId;
    try { uid = stored ? JSON.parse(stored).acctId : userId; } catch { /* signed out */ }
    return `web-${uid}`;
  },
};
